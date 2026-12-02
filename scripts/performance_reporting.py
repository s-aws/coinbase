#!/usr/bin/env python3
"""Reusable, bounded reporting for exchange-free performance harnesses."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import gc
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence


REPORT_SCHEMA = "performance-baseline/v1"
MAX_TIMING_SAMPLES_PER_OBSERVATION = 100_000


def _finite_float(value: Any, *, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{name} must be numeric") from error
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be finite")
    return parsed


def nearest_rank(values: Sequence[float], percentile: float) -> float:
    """Return the deterministic nearest-rank percentile for finite values."""

    if not values:
        raise ValueError("nearest_rank requires at least one value")
    percentile_value = _finite_float(percentile, name="percentile")
    if percentile_value < 0 or percentile_value > 100:
        raise ValueError("percentile must be between zero and 100")
    ordered = sorted(
        _finite_float(value, name="sample")
        for value in values
    )
    rank = max(1, math.ceil(percentile_value / 100.0 * len(ordered)))
    return ordered[rank - 1]


def summarize_values(
    values: Sequence[float],
    *,
    unit: str,
) -> dict[str, int | float | str]:
    """Summarize values without retaining raw samples in the report."""

    if not values:
        raise ValueError("summary requires at least one value")
    admitted = [_finite_float(value, name="sample") for value in values]

    def rounded(value: float) -> float:
        return round(value, 6)

    return {
        "unit": unit,
        "count": len(admitted),
        "minimum": rounded(min(admitted)),
        "p50": rounded(nearest_rank(admitted, 50)),
        "p95": rounded(nearest_rank(admitted, 95)),
        "p99": rounded(nearest_rank(admitted, 99)),
        "maximum": rounded(max(admitted)),
        "mean": rounded(statistics.fmean(admitted)),
    }


def current_rss_bytes() -> int:
    """Read current resident memory from Linux procfs."""

    with open("/proc/self/status", encoding="utf-8") as status_file:
        for line in status_file:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    raise RuntimeError("VmRSS is unavailable in /proc/self/status")


def open_fd_count() -> int:
    """Return the current Linux file-descriptor count."""

    return len(os.listdir("/proc/self/fd"))


def _validate_json_object(value: Mapping[str, Any], *, name: str) -> None:
    try:
        json.dumps(value, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be finite JSON data") from error


@dataclass(frozen=True, slots=True)
class WorkloadObservation:
    """One measured repetition before raw samples are summarized."""

    name: str
    item_count: int
    timings_ms: Mapping[str, Sequence[float]]
    parameters: Mapping[str, Any]
    correctness: Mapping[str, bool]
    measurements: Mapping[str, Any]

    def validate(self) -> None:
        if not self.name:
            raise ValueError("workload name cannot be empty")
        if self.item_count <= 0:
            raise ValueError("workload item_count must be positive")
        if not self.timings_ms:
            raise ValueError("workload must provide timing samples")
        sample_count = 0
        for timing_name, samples in self.timings_ms.items():
            if not timing_name or not samples:
                raise ValueError("every timing series must be named and non-empty")
            for sample in samples:
                admitted = _finite_float(sample, name=timing_name)
                if admitted < 0:
                    raise ValueError(f"{timing_name} cannot contain negative timing")
            sample_count += len(samples)
        if sample_count > MAX_TIMING_SAMPLES_PER_OBSERVATION:
            raise ValueError(
                "workload timing sample bound exceeded: "
                f"{sample_count} > {MAX_TIMING_SAMPLES_PER_OBSERVATION}"
            )
        if not self.correctness:
            raise ValueError("workload must provide correctness assertions")
        if any(not isinstance(value, bool) for value in self.correctness.values()):
            raise ValueError("correctness assertion values must be booleans")
        _validate_json_object(self.parameters, name="parameters")
        _validate_json_object(self.measurements, name="measurements")


def _noop() -> None:
    return None


@dataclass(frozen=True, slots=True)
class PreparedWorkload:
    """Warm workload state with one measured run and unmeasured teardown."""

    run: Callable[[], WorkloadObservation]
    close: Callable[[], None] = _noop


_RESOURCE_UNITS = {
    "wall_ms": "ms",
    "cpu_ms": "ms",
    "one_core_cpu_utilization_percent": "percent",
    "rss_before_bytes": "bytes",
    "rss_after_bytes": "bytes",
    "rss_delta_bytes": "bytes",
    "rss_growth_bytes": "bytes",
    "thread_growth": "count",
    "fd_growth": "count",
}


def run_repeated_workload(
    *,
    name: str,
    repetitions: int,
    prepare: Callable[[int], PreparedWorkload],
) -> dict[str, Any]:
    """Prepare, measure, tear down, and summarize a repeated workload.

    Preparation and warm-up happen before the wall/CPU measurement window.
    Teardown happens after that window but before leak/resource accounting.
    Preparation callbacks must clean up their own partial state if they fail.
    """

    if repetitions <= 0:
        raise ValueError("repetitions must be positive")
    repetition_reports = []
    aggregate_timings: dict[str, list[float]] = defaultdict(list)
    aggregate_resources: dict[str, list[float]] = defaultdict(list)
    aggregate_throughput = []
    aggregate_assertions: dict[str, list[bool]] = defaultdict(list)
    violations = []
    expected_parameters: Mapping[str, Any] | None = None
    total_items = 0

    for repetition_index in range(repetitions):
        gc.collect()
        rss_before = current_rss_bytes()
        threads_before = threading.active_count()
        fds_before = open_fd_count()
        prepared = prepare(repetition_index)
        cpu_started = time.process_time()
        wall_started = time.perf_counter()
        try:
            observation = prepared.run()
            wall_seconds = time.perf_counter() - wall_started
            cpu_seconds = time.process_time() - cpu_started
        finally:
            prepared.close()
        rss_after = current_rss_bytes()
        threads_after = threading.active_count()
        fds_after = open_fd_count()

        observation.validate()
        if observation.name != name:
            raise ValueError(
                f"workload returned name {observation.name!r}, expected {name!r}"
            )
        if expected_parameters is None:
            expected_parameters = dict(observation.parameters)
        elif dict(observation.parameters) != dict(expected_parameters):
            raise ValueError("workload parameters changed between repetitions")

        wall_ms = wall_seconds * 1_000.0
        cpu_ms = cpu_seconds * 1_000.0
        resource_values = {
            "wall_ms": wall_ms,
            "cpu_ms": cpu_ms,
            "one_core_cpu_utilization_percent": (
                cpu_seconds / wall_seconds * 100.0 if wall_seconds else 0.0
            ),
            "rss_before_bytes": rss_before,
            "rss_after_bytes": rss_after,
            "rss_delta_bytes": rss_after - rss_before,
            "rss_growth_bytes": max(0, rss_after - rss_before),
            "thread_growth": threads_after - threads_before,
            "fd_growth": fds_after - fds_before,
        }
        throughput = observation.item_count / wall_seconds
        timing_summaries = {
            timing_name: summarize_values(samples, unit="ms")
            for timing_name, samples in sorted(observation.timings_ms.items())
        }
        assertion_values = dict(sorted(observation.correctness.items()))
        failed_assertions = [
            assertion_name
            for assertion_name, passed in assertion_values.items()
            if not passed
        ]
        for assertion_name in failed_assertions:
            violations.append(
                f"{name} repetition {repetition_index + 1}: "
                f"{assertion_name} failed"
            )

        repetition_reports.append({
            "repetition": repetition_index + 1,
            "item_count": observation.item_count,
            "timings": timing_summaries,
            "throughput_items_per_second": round(throughput, 6),
            "resources": {
                resource_name: round(float(value), 6)
                for resource_name, value in resource_values.items()
            },
            "correctness": {
                "passed": not failed_assertions,
                "assertions": assertion_values,
            },
            "measurements": dict(observation.measurements),
        })

        for timing_name, samples in observation.timings_ms.items():
            aggregate_timings[timing_name].extend(float(value) for value in samples)
        for resource_name, value in resource_values.items():
            aggregate_resources[resource_name].append(float(value))
        aggregate_throughput.append(throughput)
        for assertion_name, passed in assertion_values.items():
            aggregate_assertions[assertion_name].append(passed)
        total_items += observation.item_count

    return {
        "name": name,
        "status": "fail" if violations else "pass",
        "parameters": dict(expected_parameters or {}),
        "repetition_count": repetitions,
        "total_item_count": total_items,
        "repetitions": repetition_reports,
        "aggregate": {
            "timings": {
                timing_name: summarize_values(samples, unit="ms")
                for timing_name, samples in sorted(aggregate_timings.items())
            },
            "throughput": summarize_values(
                aggregate_throughput,
                unit="items_per_second",
            ),
            "resources": {
                resource_name: summarize_values(
                    values,
                    unit=_RESOURCE_UNITS[resource_name],
                )
                for resource_name, values in sorted(aggregate_resources.items())
            },
            "correctness": {
                "passed": not violations,
                "assertions": {
                    assertion_name: all(values)
                    for assertion_name, values in sorted(
                        aggregate_assertions.items()
                    )
                },
            },
        },
        "violations": violations,
    }


def _git_output(project_root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=project_root,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return completed.stdout.strip()


def _cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as cpu_info:
            for line in cpu_info:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def environment_metadata(project_root: Path) -> dict[str, Any]:
    """Capture reproducibility metadata without reading credentials."""

    status_lines = [
        line
        for line in _git_output(
            project_root,
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ).splitlines()
        if line
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_output(project_root, "rev-parse", "HEAD"),
        "git_dirty": bool(status_lines),
        "git_dirty_path_count": len(status_lines),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable": str(Path(sys.executable).resolve()),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "cpu_model": _cpu_model(),
    }


def build_report(
    *,
    project_root: Path,
    profile: str,
    repetitions: int,
    configuration: Mapping[str, Any],
    workloads: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the versioned top-level baseline report."""

    workload_reports = [dict(workload) for workload in workloads]
    violations = [
        violation
        for workload in workload_reports
        for violation in workload.get("violations", [])
    ]
    report = {
        "schema": REPORT_SCHEMA,
        "status": "fail" if violations else "pass",
        "profile": profile,
        "repetitions": repetitions,
        "environment": environment_metadata(project_root),
        "configuration": dict(configuration),
        "workloads": workload_reports,
        "violations": violations,
    }
    json.dumps(report, allow_nan=False, sort_keys=True)
    return report


def serialize_report(report: Mapping[str, Any]) -> str:
    """Serialize strict JSON with deterministic field ordering."""

    return json.dumps(
        report,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    ) + "\n"


def write_report(path: Path, report: Mapping[str, Any]) -> None:
    """Atomically persist one complete report."""

    output_path = path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = serialize_report(report)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=output_path.parent,
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        temporary.write(payload)
        temporary.flush()
        os.fsync(temporary.fileno())
        temporary_path = Path(temporary.name)
    try:
        os.replace(temporary_path, output_path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
