"""Regression contracts for the exchange-free performance baseline harness."""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import stat
import subprocess

import pytest

import scripts.performance_reporting as performance_reporting
from scripts.performance_reporting import (
    PreparedWorkload,
    REPORT_SCHEMA,
    WorkloadObservation,
    nearest_rank,
    run_repeated_workload,
    summarize_values,
)


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = PROJECT_ROOT / "scripts" / "performance_baseline.py"
LAUNCHER = PROJECT_ROOT / "scripts" / "run_performance_baseline.sh"


def test_performance_percentiles_use_deterministic_nearest_rank() -> None:
    values = [4.0, 1.0, 3.0, 2.0]

    assert nearest_rank(values, 0) == 1.0
    assert nearest_rank(values, 50) == 2.0
    assert nearest_rank(values, 95) == 4.0
    assert nearest_rank(values, 99) == 4.0
    assert summarize_values(values, unit="ms") == {
        "unit": "ms",
        "count": 4,
        "minimum": 1.0,
        "p50": 2.0,
        "p95": 4.0,
        "p99": 4.0,
        "maximum": 4.0,
        "mean": 2.5,
    }


@pytest.mark.parametrize(
    ("samples", "message"),
    [
        ([-0.01], "negative timing"),
        ([math.nan], "finite"),
    ],
)
def test_performance_observation_rejects_invalid_timing_samples(
    samples: list[float],
    message: str,
) -> None:
    observation = WorkloadObservation(
        name="invalid",
        item_count=1,
        timings_ms={"service": samples},
        parameters={},
        correctness={"completed": True},
        measurements={},
    )

    with pytest.raises(ValueError, match=message):
        observation.validate()


def test_repeated_workload_summarizes_samples_and_correctness() -> None:
    def prepare(repetition: int) -> PreparedWorkload:
        return PreparedWorkload(
            run=lambda: WorkloadObservation(
                name="sample",
                item_count=2,
                timings_ms={
                    "service": [1.0 + repetition, 2.0 + repetition],
                },
                parameters={"items": 2},
                correctness={"completed": True, "ordered": True},
                measurements={"pending": 0},
            ),
        )

    report = run_repeated_workload(
        name="sample",
        repetitions=2,
        prepare=prepare,
    )

    assert report["status"] == "pass"
    assert report["repetition_count"] == 2
    assert report["total_item_count"] == 4
    assert report["aggregate"]["timings"]["service"] == {
        "unit": "ms",
        "count": 4,
        "minimum": 1.0,
        "p50": 2.0,
        "p95": 3.0,
        "p99": 3.0,
        "maximum": 3.0,
        "mean": 2.0,
    }
    assert report["aggregate"]["correctness"] == {
        "passed": True,
        "assertions": {"completed": True, "ordered": True},
    }
    assert all(
        set(repetition["timings"]["service"])
        == {"unit", "count", "minimum", "p50", "p95", "p99", "maximum", "mean"}
        for repetition in report["repetitions"]
    )


def test_repeated_workload_excludes_preparation_and_teardown_from_timing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"wall": 0.0, "cpu": 0.0}
    lifecycle = []
    monkeypatch.setattr(
        performance_reporting.time,
        "perf_counter",
        lambda: clock["wall"],
    )
    monkeypatch.setattr(
        performance_reporting.time,
        "process_time",
        lambda: clock["cpu"],
    )
    def current_rss_bytes() -> int:
        lifecycle.append("resource")
        return 0

    monkeypatch.setattr(
        performance_reporting,
        "current_rss_bytes",
        current_rss_bytes,
    )
    monkeypatch.setattr(performance_reporting, "open_fd_count", lambda: 0)
    monkeypatch.setattr(
        performance_reporting.threading,
        "active_count",
        lambda: 1,
    )

    def prepare(_repetition: int) -> PreparedWorkload:
        lifecycle.append("prepare")
        clock["wall"] += 100.0
        clock["cpu"] += 100.0

        def run() -> WorkloadObservation:
            lifecycle.append("run")
            clock["wall"] += 0.25
            clock["cpu"] += 0.1
            return WorkloadObservation(
                name="measurement_window",
                item_count=2,
                timings_ms={"service": [1.0]},
                parameters={},
                correctness={"completed": True},
                measurements={},
            )

        def close() -> None:
            lifecycle.append("close")
            clock["wall"] += 50.0
            clock["cpu"] += 50.0

        return PreparedWorkload(run=run, close=close)

    report = run_repeated_workload(
        name="measurement_window",
        repetitions=1,
        prepare=prepare,
    )

    repetition = report["repetitions"][0]
    assert lifecycle == ["resource", "prepare", "run", "close", "resource"]
    assert repetition["resources"]["wall_ms"] == 250.0
    assert repetition["resources"]["cpu_ms"] == 100.0
    assert repetition["throughput_items_per_second"] == 8.0


def test_performance_baseline_smoke_is_offline_bounded_and_serializable(
    tmp_path: Path,
) -> None:
    output_path = tmp_path / "baseline.json"
    completed = subprocess.run(
        [
            str(LAUNCHER),
            "--profile",
            "smoke",
            "--ticker-events",
            "4",
            "--dispatcher-requests",
            "4",
            "--rest-concurrent-reads",
            "2",
            "--rest-serial-reads",
            "2",
            "--operator-orders-per-batch",
            "1000",
            "--operator-batches",
            "1",
            "--warmup-items",
            "1",
            "--output",
            str(output_path),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert output_path.read_text(encoding="utf-8") == completed.stdout
    report = json.loads(completed.stdout)
    assert report["schema"] == REPORT_SCHEMA
    assert report["status"] == "pass"
    assert report["profile"] == "smoke"
    assert report["repetitions"] == 1
    assert isinstance(report["environment"]["git_dirty"], bool)
    assert len(report["environment"]["git_commit"]) == 40

    workloads = {workload["name"]: workload for workload in report["workloads"]}
    assert set(workloads) == {
        "public_ticker",
        "keyed_dispatch",
        "rest_read_admission",
        "operator_publication",
    }
    assert all(workload["status"] == "pass" for workload in workloads.values())
    assert all(
        workload["aggregate"]["correctness"]["passed"]
        for workload in workloads.values()
    )

    ticker = workloads["public_ticker"]
    assert ticker["aggregate"]["timings"]["direct.end_to_end"]["count"] == 4
    assert ticker["aggregate"]["timings"]["queued.end_to_end"]["count"] == 4
    assert ticker["aggregate"]["correctness"]["assertions"][
        "recovery.full_queue_emits_continuity_boundary"
    ]

    dispatch = workloads["keyed_dispatch"]
    dispatch_measurements = dispatch["repetitions"][0]["measurements"]
    assert dispatch_measurements["same_key"]["pending_after"] == 0
    assert dispatch_measurements["same_key"]["max_concurrent_service"] == 1
    assert dispatch_measurements["independent_keys"]["max_concurrent_service"] > 1

    rest = workloads["rest_read_admission"]
    rest_measurements = rest["repetitions"][0]["measurements"]
    assert rest_measurements["max_concurrent_fake_sdk_calls"] == 1
    assert rest_measurements["exchange_calls"] == 0
    assert rest_measurements["database_calls"] == 0

    operator = workloads["operator_publication"]
    operator_measurements = operator["repetitions"][0]["measurements"]
    assert operator_measurements["retained_orders"] == 1000
    assert operator_measurements["retained_logs"] == 100
    assert operator_measurements["pending_asyncio_tasks"] == 0
    assert operator_measurements["exchange_calls"] == 0
    assert operator_measurements["database_calls"] == 0


def test_baseline_profile_requires_at_least_five_repetitions() -> None:
    completed = subprocess.run(
        [
            str(LAUNCHER),
            "--profile",
            "baseline",
            "--repetitions",
            "4",
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert completed.returncode == 2
    assert "baseline profile requires at least five repetitions" in completed.stderr


def test_performance_harness_source_forbids_live_clients_and_database_imports() -> None:
    source = RUNNER.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported_modules.update(
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    )

    assert not any(
        module == "database" or module.startswith("database.")
        for module in imported_modules
    )
    assert "CoinbaseClient" not in source
    assert "RESTClient(" not in source
    assert "performance harness must not create a WebSocket" in source
    assert "performance harness must not run a WebSocket" in source
    assert LAUNCHER.stat().st_mode & stat.S_IXUSR
