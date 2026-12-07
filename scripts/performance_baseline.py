#!/usr/bin/env python3
"""Run the exchange-free Stage 10.2A attributable performance baseline."""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
import math
from pathlib import Path
from queue import Queue
import sys
import threading
import time
from typing import Any, Callable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from business.public_market_data import (  # noqa: E402
    PublicMarketDataComponent,
    _COINBASE_MESSAGE_TIMESTAMP_KEY,
    _MARKET_CONTINUITY_BOUNDARY_KEY,
    _TICKER_RECEIVED_MONOTONIC_KEY,
)
from core.enums import (  # noqa: E402
    ChannelType,
    TickerPublicationDisposition,
)
from core.user_feed_processor import KeyedSerialDispatcher  # noqa: E402
from external.coinbase_client import (  # noqa: E402
    _ReadOnlyRateLimitGate,
    _ReadRateLimitBudget,
)
from operator_projection import (  # noqa: E402
    MAX_OPERATOR_LOGS,
    MAX_TERMINAL_OPERATOR_ORDERS,
)
from scripts.performance_reporting import (  # noqa: E402
    PreparedWorkload,
    WorkloadObservation,
    build_report,
    run_repeated_workload,
    serialize_report,
    write_report,
)
from scripts.stress_cancel_burst import (  # noqa: E402
    FastDashboardClient,
    _emit_cancellation_batch,
    _fresh_operator_projection,
    _fresh_operator_transport,
    _wait_for_publisher,
)


_BENCHMARK_SEQUENCE_KEY = "_performance_sequence"
_FIXED_EVENT_TIME = "2026-12-02T12:00:00Z"
_MAX_REPETITIONS = 50
_MAX_WORKLOAD_ITEMS = 10_000
_MAX_TICKER_EVENTS = 4_000


def _bounded_int(
    minimum: int,
    maximum: int,
) -> Callable[[str], int]:
    def parse(value: str) -> int:
        parsed = int(value)
        if parsed < minimum or parsed > maximum:
            raise argparse.ArgumentTypeError(
                f"must be between {minimum} and {maximum}"
            )
        return parsed

    return parse


def _bounded_float(
    minimum: float,
    maximum: float,
) -> Callable[[str], float]:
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
            "Run the database-free, exchange-free Stage 10.2A performance "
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
        "--warmup-items",
        type=_bounded_int(1, _MAX_WORKLOAD_ITEMS),
    )
    parser.add_argument(
        "--ticker-events",
        type=_bounded_int(2, _MAX_TICKER_EVENTS),
    )
    parser.add_argument(
        "--ticker-sink-delay-ms",
        type=_bounded_float(0.0, 100.0),
        default=0.0,
    )
    parser.add_argument(
        "--dispatcher-requests",
        type=_bounded_int(2, _MAX_WORKLOAD_ITEMS),
    )
    parser.add_argument(
        "--dispatcher-workers",
        type=_bounded_int(2, 64),
        default=4,
    )
    parser.add_argument(
        "--dispatcher-service-ms",
        type=_bounded_float(0.01, 100.0),
        default=1.0,
    )
    parser.add_argument(
        "--rest-concurrent-reads",
        type=_bounded_int(2, 64),
    )
    parser.add_argument(
        "--rest-serial-reads",
        type=_bounded_int(2, _MAX_WORKLOAD_ITEMS),
    )
    parser.add_argument(
        "--rest-service-ms",
        type=_bounded_float(0.0, 100.0),
        default=0.25,
    )
    parser.add_argument(
        "--rest-spacing-ms",
        type=_bounded_float(0.1, 1_000.0),
        default=2.0,
    )
    parser.add_argument(
        "--rest-cooldown-ms",
        type=_bounded_float(0.1, 1_000.0),
        default=3.0,
    )
    parser.add_argument(
        "--operator-orders-per-batch",
        type=_bounded_int(1, _MAX_WORKLOAD_ITEMS),
    )
    parser.add_argument(
        "--operator-batches",
        type=_bounded_int(1, _MAX_WORKLOAD_ITEMS),
    )
    parser.add_argument(
        "--operator-publish-interval-ms",
        type=_bounded_float(0.01, 1_000.0),
        default=1.0,
    )
    parser.add_argument(
        "--settle-timeout-seconds",
        type=_bounded_float(0.1, 60.0),
        default=5.0,
    )
    parser.add_argument("--output", type=Path)
    return parser


def _resolve_configuration(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> dict[str, Any]:
    smoke = args.profile == "smoke"
    repetitions = args.repetitions if args.repetitions is not None else (1 if smoke else 5)
    if not smoke and repetitions < 5:
        parser.error("baseline profile requires at least five repetitions")

    configuration = {
        "profile": args.profile,
        "repetitions": repetitions,
        "warmup_items": (
            args.warmup_items
            if args.warmup_items is not None
            else (4 if smoke else 25)
        ),
        "ticker_events": (
            args.ticker_events
            if args.ticker_events is not None
            else (20 if smoke else 200)
        ),
        "ticker_sink_delay_ms": args.ticker_sink_delay_ms,
        "dispatcher_requests": (
            args.dispatcher_requests
            if args.dispatcher_requests is not None
            else (20 if smoke else 200)
        ),
        "dispatcher_workers": args.dispatcher_workers,
        "dispatcher_service_ms": args.dispatcher_service_ms,
        "rest_concurrent_reads": (
            args.rest_concurrent_reads
            if args.rest_concurrent_reads is not None
            else (4 if smoke else 8)
        ),
        "rest_serial_reads": (
            args.rest_serial_reads
            if args.rest_serial_reads is not None
            else (3 if smoke else 10)
        ),
        "rest_service_ms": args.rest_service_ms,
        "rest_spacing_ms": args.rest_spacing_ms,
        "rest_cooldown_ms": args.rest_cooldown_ms,
        "operator_orders_per_batch": (
            args.operator_orders_per_batch
            if args.operator_orders_per_batch is not None
            else (20 if smoke else 100)
        ),
        "operator_batches": (
            args.operator_batches
            if args.operator_batches is not None
            else (2 if smoke else 4)
        ),
        "operator_publish_interval_ms": args.operator_publish_interval_ms,
        "settle_timeout_seconds": args.settle_timeout_seconds,
    }
    return configuration


class _TickerTrace:
    """Thread-safe per-event timings recorded by injected fake sinks."""

    def __init__(self, service_delay_seconds: float) -> None:
        self._service_delay_seconds = service_delay_seconds
        self._lock = threading.Lock()
        self._local = threading.local()
        self._received_ns: dict[int, int] = {}
        self._first_started_ns: dict[int, int] = {}
        self._completed_ns: dict[int, int] = {}
        self._stages_ms: dict[str, list[float]] = defaultdict(list)

    def register(self, sequence: int, received_ns: int) -> None:
        with self._lock:
            self._received_ns[sequence] = received_ns

    def reset(self) -> None:
        with self._lock:
            self._received_ns.clear()
            self._first_started_ns.clear()
            self._completed_ns.clear()
            self._stages_ms.clear()
        self._local.sequence = None

    def stage(
        self,
        name: str,
        *,
        sequence: int | None = None,
        terminal: bool = False,
    ) -> None:
        if sequence is not None:
            self._local.sequence = sequence
        else:
            sequence = getattr(self._local, "sequence", None)
        if sequence is None:
            raise RuntimeError(f"ticker stage {name} has no active sequence")

        started_ns = time.perf_counter_ns()
        with self._lock:
            self._first_started_ns.setdefault(sequence, started_ns)
        if self._service_delay_seconds:
            time.sleep(self._service_delay_seconds)
        finished_ns = time.perf_counter_ns()
        with self._lock:
            self._stages_ms[name].append((finished_ns - started_ns) / 1_000_000)
            if terminal:
                self._completed_ns[sequence] = finished_ns

    def snapshot(self, expected_count: int) -> tuple[dict[str, list[float]], dict[str, Any]]:
        with self._lock:
            sequences = sorted(self._received_ns)
            completed = dict(self._completed_ns)
            first_started = dict(self._first_started_ns)
            stages = {
                name: list(values)
                for name, values in self._stages_ms.items()
            }
            received = dict(self._received_ns)

        queue_wait_ms = []
        service_ms = []
        end_to_end_ms = []
        for sequence in sequences:
            if sequence not in first_started or sequence not in completed:
                continue
            queue_wait_ms.append(
                (first_started[sequence] - received[sequence]) / 1_000_000
            )
            service_ms.append(
                (completed[sequence] - first_started[sequence]) / 1_000_000
            )
            end_to_end_ms.append(
                (completed[sequence] - received[sequence]) / 1_000_000
            )
        timings = {
            "queue_wait": queue_wait_ms,
            "service": service_ms,
            "end_to_end": end_to_end_ms,
            **{f"stage.{name}": values for name, values in stages.items()},
        }
        measurements = {
            "registered_events": len(sequences),
            "completed_events": len(completed),
            "expected_events": expected_count,
            "stage_call_counts": {
                name: len(values)
                for name, values in sorted(stages.items())
            },
        }
        return timings, measurements


class _TimedStrategySink:
    def __init__(self, trace: _TickerTrace) -> None:
        self._trace = trace

    def set_public_market_feed_available(self, _available: bool) -> None:
        pass

    def publish_ticker_update(
        self,
        _product_id: str,
        ticker_data: dict[str, Any],
        *,
        event_time: Any = None,
    ) -> TickerPublicationDisposition:
        del event_time
        self._trace.stage(
            "strategy",
            sequence=int(ticker_data[_BENCHMARK_SEQUENCE_KEY]),
        )
        return TickerPublicationDisposition.ACCEPTED

    def publish_market_continuity_boundary(
        self,
        _boundary: Any,
        *,
        event_time: Any = None,
    ) -> tuple[str, ...]:
        del event_time
        self._trace.stage("continuity")
        return ()

    def process_due_anchor_repricing(
        self,
        _product_id: str,
        ticker_data: dict[str, Any],
        *,
        event_time: Any = None,
        received_monotonic: float | None = None,
    ) -> int:
        del event_time, received_monotonic
        self._trace.stage(
            "anchor",
            sequence=int(ticker_data[_BENCHMARK_SEQUENCE_KEY]),
            terminal=True,
        )
        return 0


class _TimedProjectionSink:
    def __init__(self, trace: _TickerTrace) -> None:
        self._trace = trace

    def publish_ticker(self, *_args: Any, **_kwargs: Any) -> None:
        self._trace.stage("projection")

    def record_spread(self, *_args: Any, **_kwargs: Any) -> None:
        self._trace.stage("spread")


class _TimedTickRecorder:
    def __init__(self, trace: _TickerTrace) -> None:
        self._trace = trace

    def record(self, *_args: Any, **_kwargs: Any) -> bool:
        self._trace.stage("recorder")
        return True

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def snapshot_health(self) -> dict[str, Any]:
        return {"available": True}


class _TimedMetricsTracker:
    def __init__(self, trace: _TickerTrace) -> None:
        self._trace = trace

    def record(self, *_args: Any, **_kwargs: Any) -> None:
        self._trace.stage("metrics")

    def snapshot(self) -> dict[str, Any]:
        return {}


class _OfflineWebSocketBuilder:
    def __call__(self, **_kwargs: Any) -> Any:
        raise RuntimeError("performance harness must not create a WebSocket")


def _offline_websocket_runner(**_kwargs: Any) -> bool:
    raise RuntimeError("performance harness must not run a WebSocket")


def _ticker_event(sequence: int) -> dict[str, Any]:
    return {
        "tickers": [{
            "product_id": "BTC-USD",
            "price": "100.00",
            "best_bid": "99.99",
            "best_ask": "100.01",
            "volume_24_h": "1000",
            _BENCHMARK_SEQUENCE_KEY: sequence,
        }],
        _COINBASE_MESSAGE_TIMESTAMP_KEY: _FIXED_EVENT_TIME,
        _TICKER_RECEIVED_MONOTONIC_KEY: time.monotonic(),
    }


def _build_ticker_component(
    trace: _TickerTrace,
    *,
    queue_maxsize: int,
) -> PublicMarketDataComponent:
    return PublicMarketDataComponent(
        product_ids=("BTC-USD",),
        public_channels=(ChannelType.TICKER.value,),
        websocket_client_builder=_OfflineWebSocketBuilder(),
        websocket_connection_runner=_offline_websocket_runner,
        strategy_sink=_TimedStrategySink(trace),
        projection_sink=_TimedProjectionSink(trace),
        trading_product_resolver=lambda product_id: product_id,
        volume_signal_writer=lambda *_args: trace.stage("volume"),
        market_tick_recorder=_TimedTickRecorder(trace),
        market_metrics_tracker=_TimedMetricsTracker(trace),
        websocket_connection_count=0,
        queue_maxsize=queue_maxsize,
    )


def _wait_for_queue(
    queue: Queue,
    *,
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while True:
        with queue.all_tasks_done:
            unfinished = queue.unfinished_tasks
        if unfinished == 0:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("public ticker queue did not quiesce")
        time.sleep(0.0005)


def _prefix_timings(
    prefix: str,
    timings: dict[str, list[float]],
) -> dict[str, list[float]]:
    return {f"{prefix}.{name}": values for name, values in timings.items()}


def _prepare_ticker_lane(
    *,
    queued: bool,
    event_count: int,
    warmup_items: int,
    service_delay_seconds: float,
    timeout_seconds: float,
) -> tuple[
    Callable[[], tuple[dict[str, list[float]], dict[str, Any], dict[str, bool]]],
    Callable[[], None],
]:
    trace = _TickerTrace(service_delay_seconds)
    queue_capacity = max(event_count, warmup_items, 2)
    component = _build_ticker_component(trace, queue_maxsize=queue_capacity)
    ticker_queue = component.event_queue[ChannelType.TICKER.value]
    worker_thread: threading.Thread | None = None
    queue_high_water = 0
    if queued:
        component._worker_queue_poll_seconds = 0.01
        worker_thread = threading.Thread(
            target=component.generate_process_event_worker(ChannelType.TICKER.value),
            name="performance-public-ticker-worker",
            daemon=True,
        )
        worker_thread.start()

    def submit(sequence: int) -> None:
        nonlocal queue_high_water
        event = _ticker_event(sequence)
        received_ns = time.perf_counter_ns()
        event[_TICKER_RECEIVED_MONOTONIC_KEY] = received_ns / 1_000_000_000
        trace.register(sequence, received_ns)
        if queued:
            ticker_queue.put_nowait(event)
            queue_high_water = max(queue_high_water, ticker_queue.qsize())
        else:
            component._process_ticker_event(event)

    def close() -> None:
        component.stop()
        if worker_thread is not None:
            worker_thread.join(timeout=timeout_seconds)
            if worker_thread.is_alive():
                raise TimeoutError("public ticker worker did not stop")

    try:
        for sequence in range(-warmup_items, 0):
            submit(sequence)
        if queued:
            _wait_for_queue(ticker_queue, timeout_seconds=timeout_seconds)
        trace.reset()
        queue_high_water = 0
    except BaseException:
        close()
        raise

    def run() -> tuple[
        dict[str, list[float]],
        dict[str, Any],
        dict[str, bool],
    ]:
        nonlocal queue_high_water
        for sequence in range(event_count):
            submit(sequence)
        if queued:
            _wait_for_queue(ticker_queue, timeout_seconds=timeout_seconds)

        timings, measurements = trace.snapshot(event_count)
        snapshot = component.snapshot_latest_tickers()
        expected_stage_count = event_count
        stage_counts = measurements["stage_call_counts"]
        correctness = {
            "all_events_completed": measurements["completed_events"] == event_count,
            "all_events_registered": measurements["registered_events"] == event_count,
            "all_ordered_stages_called": all(
                stage_counts.get(stage) == expected_stage_count
                for stage in (
                    "strategy",
                    "projection",
                    "spread",
                    "recorder",
                    "metrics",
                    "volume",
                    "anchor",
                )
            ),
            "latest_ticker_retained": snapshot.get("BTC-USD", {}).get(
                _BENCHMARK_SEQUENCE_KEY
            ) == event_count - 1,
            "queue_drained": ticker_queue.unfinished_tasks == 0,
        }
        measurements.update({
            "queue_capacity": queue_capacity,
            "queue_high_water": queue_high_water,
            "latest_ticker_count": len(snapshot),
        })
        return timings, measurements, correctness

    return run, close


def _ticker_recovery_probe() -> tuple[dict[str, Any], dict[str, bool]]:
    trace = _TickerTrace(0.0)
    component = _build_ticker_component(trace, queue_maxsize=2)
    channel = ChannelType.TICKER.value
    try:
        first = _ticker_event(1)
        second = _ticker_event(2)
        third = _ticker_event(3)
        first[_COINBASE_MESSAGE_TIMESTAMP_KEY] = "2026-12-02T12:00:01Z"
        second[_COINBASE_MESSAGE_TIMESTAMP_KEY] = "2026-12-02T12:00:02Z"
        third[_COINBASE_MESSAGE_TIMESTAMP_KEY] = "2026-12-02T12:00:03Z"
        component._enqueue_ticker_event_with_recovery(channel, first)
        component._enqueue_ticker_event_with_recovery(channel, second)
        discarded_count, boundary = component._enqueue_ticker_event_with_recovery(
            channel,
            third,
        )
        retained = component.event_queue[channel].get_nowait()
        component.event_queue[channel].task_done()
        boundary_snapshot = boundary.snapshot() if boundary is not None else None
        return (
            {
                "discarded_event_count": discarded_count,
                "retained_sequence": retained["tickers"][0][
                    _BENCHMARK_SEQUENCE_KEY
                ],
                "recovery_boundary": boundary_snapshot,
            },
            {
                "full_queue_discards_exact_backlog": discarded_count == 2,
                "full_queue_retains_newest_event": (
                    retained["tickers"][0][_BENCHMARK_SEQUENCE_KEY] == 3
                ),
                "full_queue_emits_continuity_boundary": boundary is not None,
                "recovery_queue_is_bounded": component.event_queue[channel].qsize() == 0,
            },
        )
    finally:
        component.stop()


def _prepare_ticker_workload(
    _repetition: int,
    *,
    event_count: int,
    warmup_items: int,
    sink_delay_ms: float,
    timeout_seconds: float,
) -> PreparedWorkload:
    recovery_measurements, recovery_correctness = _ticker_recovery_probe()
    direct_run, direct_close = _prepare_ticker_lane(
        queued=False,
        event_count=event_count,
        warmup_items=warmup_items,
        service_delay_seconds=sink_delay_ms / 1_000.0,
        timeout_seconds=timeout_seconds,
    )
    try:
        queued_run, queued_close = _prepare_ticker_lane(
            queued=True,
            event_count=event_count,
            warmup_items=warmup_items,
            service_delay_seconds=sink_delay_ms / 1_000.0,
            timeout_seconds=timeout_seconds,
        )
    except BaseException:
        direct_close()
        raise

    def run() -> WorkloadObservation:
        direct = direct_run()
        queued = queued_run()
        timings = {
            **_prefix_timings("direct", direct[0]),
            **_prefix_timings("queued", queued[0]),
        }
        correctness = {
            **{f"direct.{name}": value for name, value in direct[2].items()},
            **{f"queued.{name}": value for name, value in queued[2].items()},
            **{
                f"recovery.{name}": value
                for name, value in recovery_correctness.items()
            },
        }
        return WorkloadObservation(
            name="public_ticker",
            item_count=event_count * 2,
            timings_ms=timings,
            parameters={
                "events_per_lane": event_count,
                "warmup_events_per_lane": warmup_items,
                "fake_sink_delay_ms": sink_delay_ms,
            },
            correctness=correctness,
            measurements={
                "direct": direct[1],
                "queued": queued[1],
                "bounded_queue_recovery": recovery_measurements,
                "exchange_calls": 0,
                "database_calls": 0,
            },
        )

    def close() -> None:
        try:
            queued_close()
        finally:
            direct_close()

    return PreparedWorkload(run=run, close=close)


def _wait_for_dispatcher(
    dispatcher: KeyedSerialDispatcher,
    *,
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while True:
        with dispatcher._lock:
            quiescent = (
                dispatcher._pending_count == 0
                and not dispatcher._queues
                and not dispatcher._active_keys
            )
        if quiescent:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("keyed dispatcher did not quiesce")
        time.sleep(0.0005)


def _prepare_dispatch_case(
    *,
    case_name: str,
    request_count: int,
    warmup_items: int,
    workers: int,
    service_seconds: float,
    timeout_seconds: float,
) -> tuple[
    Callable[[], tuple[dict[str, list[float]], dict[str, Any], dict[str, bool]]],
    Callable[[], None],
]:
    lock = threading.Lock()
    submitted_ns: dict[int, int] = {}
    started_ns: dict[int, int] = {}
    completed_ns: dict[int, int] = {}
    expected_by_key: dict[str, list[int]] = defaultdict(list)
    started_by_key: dict[str, list[int]] = defaultdict(list)
    active = 0
    max_active = 0
    pending_high_water = 0

    def key_for(index: int) -> str:
        if case_name == "same_key":
            return "client-order-0"
        return f"client-order-{index % workers}"

    def execute(index: int, key: str, measured: bool) -> None:
        nonlocal active, max_active
        started = time.perf_counter_ns()
        with lock:
            active += 1
            max_active = max(max_active, active)
            if measured:
                started_ns[index] = started
                started_by_key[key].append(index)
        try:
            time.sleep(service_seconds)
        finally:
            completed = time.perf_counter_ns()
            with lock:
                if measured:
                    completed_ns[index] = completed
                active -= 1

    executor = ThreadPoolExecutor(
        max_workers=workers,
        thread_name_prefix=f"performance-dispatch-{case_name}",
    )
    dispatcher = KeyedSerialDispatcher(
        executor,
        max_pending=max(request_count, warmup_items) + workers,
    )
    try:
        warmup_futures = [
            dispatcher.submit(
                f"warmup-{key_for(index)}",
                execute,
                index,
                f"warmup-{key_for(index)}",
                False,
            )
            for index in range(warmup_items)
        ]
        for future in warmup_futures:
            future.result(timeout=timeout_seconds)
        _wait_for_dispatcher(dispatcher, timeout_seconds=timeout_seconds)
        with lock:
            max_active = 0
    except BaseException:
        dispatcher.close()
        executor.shutdown(wait=True, cancel_futures=True)
        raise

    def run() -> tuple[
        dict[str, list[float]],
        dict[str, Any],
        dict[str, bool],
    ]:
        nonlocal pending_high_water
        futures: list[Future] = []
        for index in range(request_count):
            key = key_for(index)
            expected_by_key[key].append(index)
            submitted_ns[index] = time.perf_counter_ns()
            futures.append(dispatcher.submit(key, execute, index, key, True))
            with dispatcher._lock:
                pending_high_water = max(
                    pending_high_water,
                    dispatcher._pending_count,
                )
        for future in futures:
            future.result(timeout=timeout_seconds)
        _wait_for_dispatcher(dispatcher, timeout_seconds=timeout_seconds)
        with dispatcher._lock:
            pending_after = dispatcher._pending_count
            queued_keys_after = len(dispatcher._queues)
            active_keys_after = len(dispatcher._active_keys)
        queue_wait_ms = [
            (started_ns[index] - submitted_ns[index]) / 1_000_000
            for index in range(request_count)
        ]
        service_ms = [
            (completed_ns[index] - started_ns[index]) / 1_000_000
            for index in range(request_count)
        ]
        end_to_end_ms = [
            (completed_ns[index] - submitted_ns[index]) / 1_000_000
            for index in range(request_count)
        ]
        fifo_preserved = all(
            started_by_key[key] == expected
            for key, expected in expected_by_key.items()
        )
        expected_parallel = case_name == "independent_keys"
        return (
            {
                "queue_wait": queue_wait_ms,
                "service": service_ms,
                "end_to_end": end_to_end_ms,
            },
            {
                "pending_high_water": pending_high_water,
                "pending_after": pending_after,
                "queued_keys_after": queued_keys_after,
                "active_keys_after": active_keys_after,
                "max_concurrent_service": max_active,
                "key_count": len(expected_by_key),
            },
            {
                "all_requests_completed": len(completed_ns) == request_count,
                "per_key_fifo_preserved": fifo_preserved,
                "dispatcher_quiescent": (
                    pending_after == 0
                    and queued_keys_after == 0
                    and active_keys_after == 0
                ),
                "same_key_serialized": (
                    max_active == 1 if not expected_parallel else True
                ),
                "independent_keys_concurrent": (
                    max_active > 1 if expected_parallel else True
                ),
            },
        )

    def close() -> None:
        dispatcher.close()
        executor.shutdown(wait=True, cancel_futures=True)

    return run, close


def _prepare_dispatcher_workload(
    _repetition: int,
    *,
    request_count: int,
    warmup_items: int,
    workers: int,
    service_ms: float,
    timeout_seconds: float,
) -> PreparedWorkload:
    same_key_run, same_key_close = _prepare_dispatch_case(
        case_name="same_key",
        request_count=request_count,
        warmup_items=warmup_items,
        workers=workers,
        service_seconds=service_ms / 1_000.0,
        timeout_seconds=timeout_seconds,
    )
    try:
        independent_run, independent_close = _prepare_dispatch_case(
            case_name="independent_keys",
            request_count=request_count,
            warmup_items=warmup_items,
            workers=workers,
            service_seconds=service_ms / 1_000.0,
            timeout_seconds=timeout_seconds,
        )
    except BaseException:
        same_key_close()
        raise

    def run() -> WorkloadObservation:
        same_key = same_key_run()
        independent = independent_run()
        return WorkloadObservation(
            name="keyed_dispatch",
            item_count=request_count * 2,
            timings_ms={
                **_prefix_timings("same_key", same_key[0]),
                **_prefix_timings("independent_keys", independent[0]),
            },
            parameters={
                "requests_per_case": request_count,
                "warmup_requests_per_case": warmup_items,
                "worker_count": workers,
                "fake_service_ms": service_ms,
            },
            correctness={
                **{
                    f"same_key.{name}": value
                    for name, value in same_key[2].items()
                },
                **{
                    f"independent_keys.{name}": value
                    for name, value in independent[2].items()
                },
            },
            measurements={
                "same_key": same_key[1],
                "independent_keys": independent[1],
                "exchange_calls": 0,
                "database_calls": 0,
            },
        )

    def close() -> None:
        try:
            independent_close()
        finally:
            same_key_close()

    return PreparedWorkload(run=run, close=close)


class _FakeReadService:
    def __init__(self, service_seconds: float) -> None:
        self._service_seconds = service_seconds
        self._lock = threading.Lock()
        self.calls = 0
        self.active = 0
        self.max_active = 0

    def call(self) -> tuple[int, int]:
        started = time.perf_counter_ns()
        with self._lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self._service_seconds:
                time.sleep(self._service_seconds)
        finally:
            with self._lock:
                self.active -= 1
        return started, time.perf_counter_ns()


def _prepare_rate_gate_workload(
    _repetition: int,
    *,
    concurrent_reads: int,
    serial_reads: int,
    warmup_items: int,
    service_ms: float,
    spacing_ms: float,
    cooldown_ms: float,
    timeout_seconds: float,
) -> PreparedWorkload:
    service = _FakeReadService(service_ms / 1_000.0)
    warmup_gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
    for _ in range(warmup_items):
        admission = warmup_gate.enter()
        service.call()
        warmup_gate.succeeded(
            admission,
            _ReadRateLimitBudget(remaining=10.0, reset_delay_seconds=None),
        )

    concurrent_gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
    barrier = threading.Barrier(concurrent_reads + 1)
    executor = ThreadPoolExecutor(
        max_workers=concurrent_reads,
        thread_name_prefix="performance-rest-gate",
    )

    # ThreadPoolExecutor starts workers lazily. Populate the pool before the
    # measurement window so thread creation is fixture preparation, not gate
    # latency or throughput.
    worker_warmup_barrier = threading.Barrier(concurrent_reads + 1)

    def warm_worker() -> None:
        worker_warmup_barrier.wait(timeout=timeout_seconds)

    try:
        worker_warmup_futures = [
            executor.submit(warm_worker)
            for _ in range(concurrent_reads)
        ]
        worker_warmup_barrier.wait(timeout=timeout_seconds)
        for future in worker_warmup_futures:
            future.result(timeout=timeout_seconds)
    except BaseException:
        executor.shutdown(wait=True, cancel_futures=True)
        raise

    def concurrent_read() -> tuple[float, float, float]:
        barrier.wait(timeout=timeout_seconds)
        submitted = time.perf_counter_ns()
        admission = concurrent_gate.enter()
        started, completed = service.call()
        concurrent_gate.succeeded(
            admission,
            _ReadRateLimitBudget(remaining=10.0, reset_delay_seconds=None),
        )
        return (
            (started - submitted) / 1_000_000,
            (completed - started) / 1_000_000,
            (completed - submitted) / 1_000_000,
        )

    def run() -> WorkloadObservation:
        timings: dict[str, list[float]] = defaultdict(list)
        futures = [executor.submit(concurrent_read) for _ in range(concurrent_reads)]
        barrier.wait(timeout=timeout_seconds)
        concurrent_results = [
            future.result(timeout=timeout_seconds)
            for future in futures
        ]
        for queue_wait, service_time, end_to_end in concurrent_results:
            timings["concurrent.queue_wait"].append(queue_wait)
            timings["concurrent.service"].append(service_time)
            timings["concurrent.end_to_end"].append(end_to_end)

        spacing_seconds = spacing_ms / 1_000.0
        spacing_gate = _ReadOnlyRateLimitGate(
            missing_budget_spacing_seconds=spacing_seconds,
        )
        spacing_waits = []
        for _ in range(serial_reads):
            submitted = time.perf_counter_ns()
            admission = spacing_gate.enter()
            started, completed = service.call()
            spacing_gate.succeeded(
                admission,
                _ReadRateLimitBudget(remaining=None, reset_delay_seconds=None),
            )
            wait_ms = (started - submitted) / 1_000_000
            spacing_waits.append(wait_ms)
            timings["missing_budget.queue_wait"].append(wait_ms)
            timings["missing_budget.service"].append(
                (completed - started) / 1_000_000
            )
            timings["missing_budget.end_to_end"].append(
                (completed - submitted) / 1_000_000
            )

        cooldown_seconds = cooldown_ms / 1_000.0
        exhausted_gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
        exhausted_seed = exhausted_gate.enter()
        service.call()
        exhausted_gate.succeeded(
            exhausted_seed,
            _ReadRateLimitBudget(
                remaining=0.0,
                reset_delay_seconds=cooldown_seconds,
            ),
        )
        exhausted_submitted = time.perf_counter_ns()
        exhausted_recovery = exhausted_gate.enter()
        exhausted_started, exhausted_completed = service.call()
        exhausted_gate.succeeded(
            exhausted_recovery,
            _ReadRateLimitBudget(remaining=10.0, reset_delay_seconds=None),
        )
        exhausted_wait_ms = (
            exhausted_started - exhausted_submitted
        ) / 1_000_000
        timings["exhausted_budget.queue_wait"].append(exhausted_wait_ms)
        timings["exhausted_budget.service"].append(
            (exhausted_completed - exhausted_started) / 1_000_000
        )
        timings["exhausted_budget.end_to_end"].append(
            (exhausted_completed - exhausted_submitted) / 1_000_000
        )

        limited_gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
        limited_seed = limited_gate.enter()
        service.call()
        limited_gate.rate_limited(limited_seed, cooldown_seconds)
        limited_submitted = time.perf_counter_ns()
        limited_recovery = limited_gate.enter()
        limited_started, limited_completed = service.call()
        limited_gate.succeeded(
            limited_recovery,
            _ReadRateLimitBudget(remaining=10.0, reset_delay_seconds=None),
        )
        limited_wait_ms = (limited_started - limited_submitted) / 1_000_000
        timings["rate_limited.queue_wait"].append(limited_wait_ms)
        timings["rate_limited.service"].append(
            (limited_completed - limited_started) / 1_000_000
        )
        timings["rate_limited.end_to_end"].append(
            (limited_completed - limited_submitted) / 1_000_000
        )

        delay_tolerance = 0.75
        expected_calls = warmup_items + concurrent_reads + serial_reads + 4
        return WorkloadObservation(
            name="rest_read_admission",
            item_count=concurrent_reads + serial_reads + 4,
            timings_ms=dict(timings),
            parameters={
                "concurrent_reads": concurrent_reads,
                "serial_missing_budget_reads": serial_reads,
                "warmup_reads": warmup_items,
                "fake_service_ms": service_ms,
                "missing_budget_spacing_ms": spacing_ms,
                "cooldown_ms": cooldown_ms,
            },
            correctness={
                "concurrent_reads_completed": (
                    len(concurrent_results) == concurrent_reads
                ),
                "fake_transport_serialized": service.max_active == 1,
                "missing_budget_spacing_observed": all(
                    wait >= spacing_ms * delay_tolerance
                    for wait in spacing_waits[1:]
                ),
                "exhausted_budget_recovery_probe": (
                    exhausted_recovery.recovery_probe
                ),
                "exhausted_budget_delay_observed": (
                    exhausted_wait_ms >= cooldown_ms * delay_tolerance
                ),
                "rate_limit_recovery_probe": limited_recovery.recovery_probe,
                "rate_limit_delay_observed": (
                    limited_wait_ms >= cooldown_ms * delay_tolerance
                ),
                "fake_call_count_exact": service.calls == expected_calls,
                "no_live_exchange_calls": True,
                "no_database_calls": True,
            },
            measurements={
                "fake_sdk_calls": service.calls,
                "max_concurrent_fake_sdk_calls": service.max_active,
                "concurrent_admission_contenders": concurrent_reads,
                "exhausted_budget_wait_ms": round(exhausted_wait_ms, 6),
                "rate_limited_wait_ms": round(limited_wait_ms, 6),
                "exchange_calls": 0,
                "database_calls": 0,
            },
        )

    def close() -> None:
        executor.shutdown(wait=True, cancel_futures=True)

    return PreparedWorkload(run=run, close=close)


def _prepare_operator_workload(
    repetition: int,
    *,
    orders_per_batch: int,
    batches: int,
    publish_interval_ms: float,
    timeout_seconds: float,
) -> PreparedWorkload:
    loop = asyncio.new_event_loop()
    client = FastDashboardClient()
    projection = _fresh_operator_projection()
    transport = _fresh_operator_transport(
        projection,
        state_publish_interval_seconds=publish_interval_ms / 1_000.0,
    )
    transport.connected_clients.add(client)
    transport.has_clients.set()
    transport.server_event_loop = loop

    warmup_batches = math.ceil(MAX_TERMINAL_OPERATOR_ORDERS / orders_per_batch)

    def drain_and_close_loop() -> None:
        if loop.is_closed():
            return
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(
                asyncio.gather(*pending, return_exceptions=True)
            )
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

    async def warm() -> None:
        for batch in range(warmup_batches):
            _emit_cancellation_batch(
                transport,
                -((repetition + 1) * 100_000 + batch + 1),
                orders_per_batch,
            )
            await _wait_for_publisher(transport, timeout_seconds)

    try:
        loop.run_until_complete(warm())
    except BaseException:
        drain_and_close_loop()
        raise

    messages_before = client.messages_sent
    bytes_before = client.bytes_sent

    async def measure() -> WorkloadObservation:
        mutation_ms = []
        publication_wait_ms = []
        end_to_end_ms = []
        for batch in range(batches):
            started = time.perf_counter_ns()
            _emit_cancellation_batch(
                transport,
                (repetition + 1) * 100_000 + batch,
                orders_per_batch,
            )
            mutated = time.perf_counter_ns()
            await _wait_for_publisher(transport, timeout_seconds)
            completed = time.perf_counter_ns()
            mutation_ms.append((mutated - started) / 1_000_000)
            publication_wait_ms.append((completed - mutated) / 1_000_000)
            end_to_end_ms.append((completed - started) / 1_000_000)

        state = projection.snapshot_state(stealth_orders={})
        current_task = asyncio.current_task()
        pending_tasks = sum(
            1
            for task in asyncio.all_tasks()
            if task is not current_task and not task.done()
        )
        publisher_messages = client.messages_sent - messages_before
        retained_orders = len(state["orders"])
        retained_logs = len(state["logs"])
        return WorkloadObservation(
            name="operator_publication",
            item_count=orders_per_batch * batches,
            timings_ms={
                "mutation": mutation_ms,
                "publication_wait": publication_wait_ms,
                "end_to_end": end_to_end_ms,
            },
            parameters={
                "orders_per_batch": orders_per_batch,
                "measured_batches": batches,
                "warmup_batches": warmup_batches,
                "warmup_orders": warmup_batches * orders_per_batch,
                "state_publish_interval_ms": publish_interval_ms,
            },
            correctness={
                "one_publication_per_batch": publisher_messages == batches,
                "terminal_history_bounded": (
                    retained_orders == MAX_TERMINAL_OPERATOR_ORDERS
                ),
                "log_history_bounded": retained_logs == MAX_OPERATOR_LOGS,
                "publisher_quiescent": (
                    not transport.state_publish_scheduled
                    and not transport.state_publish_dirty
                ),
                "no_pending_asyncio_tasks": pending_tasks == 0,
                "no_live_exchange_calls": True,
                "no_database_calls": True,
            },
            measurements={
                "publisher_messages": publisher_messages,
                "bytes_sent": client.bytes_sent - bytes_before,
                "retained_orders": retained_orders,
                "retained_logs": retained_logs,
                "connected_clients": len(transport.connected_clients),
                "pending_asyncio_tasks": pending_tasks,
                "exchange_calls": 0,
                "database_calls": 0,
            },
        )

    def run() -> WorkloadObservation:
        return loop.run_until_complete(measure())

    def close() -> None:
        transport.connected_clients.discard(client)
        transport.has_clients.clear()
        try:
            if not client.closed:
                loop.run_until_complete(client.close())
        finally:
            drain_and_close_loop()

    return PreparedWorkload(run=run, close=close)


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    configuration = _resolve_configuration(parser, args)
    repetitions = int(configuration["repetitions"])
    warmup_items = int(configuration["warmup_items"])
    timeout_seconds = float(configuration["settle_timeout_seconds"])

    workloads = [
        run_repeated_workload(
            name="public_ticker",
            repetitions=repetitions,
            prepare=lambda repetition: _prepare_ticker_workload(
                repetition,
                event_count=int(configuration["ticker_events"]),
                warmup_items=warmup_items,
                sink_delay_ms=float(configuration["ticker_sink_delay_ms"]),
                timeout_seconds=timeout_seconds,
            ),
        ),
        run_repeated_workload(
            name="keyed_dispatch",
            repetitions=repetitions,
            prepare=lambda repetition: _prepare_dispatcher_workload(
                repetition,
                request_count=int(configuration["dispatcher_requests"]),
                warmup_items=warmup_items,
                workers=int(configuration["dispatcher_workers"]),
                service_ms=float(configuration["dispatcher_service_ms"]),
                timeout_seconds=timeout_seconds,
            ),
        ),
        run_repeated_workload(
            name="rest_read_admission",
            repetitions=repetitions,
            prepare=lambda repetition: _prepare_rate_gate_workload(
                repetition,
                concurrent_reads=int(configuration["rest_concurrent_reads"]),
                serial_reads=int(configuration["rest_serial_reads"]),
                warmup_items=warmup_items,
                service_ms=float(configuration["rest_service_ms"]),
                spacing_ms=float(configuration["rest_spacing_ms"]),
                cooldown_ms=float(configuration["rest_cooldown_ms"]),
                timeout_seconds=timeout_seconds,
            ),
        ),
        run_repeated_workload(
            name="operator_publication",
            repetitions=repetitions,
            prepare=lambda repetition: _prepare_operator_workload(
                repetition,
                orders_per_batch=int(
                    configuration["operator_orders_per_batch"]
                ),
                batches=int(configuration["operator_batches"]),
                publish_interval_ms=float(
                    configuration["operator_publish_interval_ms"]
                ),
                timeout_seconds=timeout_seconds,
            ),
        ),
    ]
    return build_report(
        project_root=PROJECT_ROOT,
        profile=str(configuration["profile"]),
        repetitions=repetitions,
        configuration=configuration,
        workloads=workloads,
    )


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    report = _run(args, parser)
    if args.output is not None:
        write_report(args.output, report)
    sys.stdout.write(serialize_report(report))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
