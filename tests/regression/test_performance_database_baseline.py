"""Regression contracts for the isolated-database performance baseline."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from scripts.performance_reporting import REPORT_SCHEMA


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = PROJECT_ROOT / "scripts" / "performance_database_baseline.py"
LAUNCHER = (
    PROJECT_ROOT / "scripts" / "run_performance_database_baseline.sh"
)


def test_database_performance_smoke_is_offline_exact_and_serializable(
    tmp_path: Path,
) -> None:
    output_path = tmp_path / "database-baseline.json"
    completed = subprocess.run(
        [
            str(LAUNCHER),
            "--profile",
            "smoke",
            "--cursor-workers",
            "2",
            "--lifecycle-events",
            "2",
            "--private-orders-per-batch",
            "2",
            "--private-batches",
            "1",
            "--private-warmup-orders",
            "1",
            "--recovery-cycles",
            "1",
            "--recovery-orders",
            "2",
            "--recovery-orders-per-envelope",
            "2",
            "--output",
            str(output_path),
        ],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert output_path.read_text(encoding="utf-8") == completed.stdout
    report = json.loads(completed.stdout)
    assert report["schema"] == REPORT_SCHEMA
    assert report["status"] == "pass"
    assert report["profile"] == "smoke"
    assert report["repetitions"] == 1
    assert report["configuration"]["database_port"] != 5432
    assert report["configuration"]["exchange_access"] == "disabled"

    workloads = {workload["name"]: workload for workload in report["workloads"]}
    assert set(workloads) == {
        "shared_cursor_contention",
        "stealth_lifecycle_delivery",
        "stealth_lifecycle_idle_poll",
        "private_event_durable_quiescence",
        "restart_recovery",
    }
    assert all(workload["status"] == "pass" for workload in workloads.values())
    assert all(
        workload["aggregate"]["correctness"]["passed"]
        for workload in workloads.values()
    )
    assert all(
        repetition["measurements"]["exchange_calls"] == 0
        for workload in workloads.values()
        for repetition in workload["repetitions"]
    )

    cursor = workloads["shared_cursor_contention"]
    assert cursor["aggregate"]["timings"]["lock_wait"]["count"] == 2
    assert cursor["repetitions"][0]["measurements"][
        "max_active_transactions"
    ] == 1

    lifecycle = workloads["stealth_lifecycle_delivery"]
    lifecycle_measurements = lifecycle["repetitions"][0]["measurements"]
    assert lifecycle_measurements["trace_counts"] == {
        "appended": 2,
        "claimed": 2,
        "delivered": 2,
    }
    assert lifecycle_measurements["projection_counts"] == {
        "event_stream": 2,
        "history": 2,
        "outbox": 2,
        "quarantined": 0,
        "snapshots": 2,
    }

    idle_poll = workloads["stealth_lifecycle_idle_poll"]
    assert idle_poll["parameters"] == {
        "dispatcher_batch_size": 8,
        "dispatcher_poll_seconds": 1.0,
        "events": 1,
        "post_commit_wake_hint": True,
        "prestart_warmup_events": 1,
    }
    idle_poll_measurements = idle_poll["repetitions"][0]["measurements"]
    assert idle_poll_measurements["trace_counts"] == {
        "appended": 1,
        "claimed": 1,
        "delivered": 1,
    }
    assert idle_poll_measurements["projection_counts"] == {
        "event_stream": 1,
        "history": 1,
        "outbox": 1,
        "quarantined": 0,
        "snapshots": 1,
    }
    assert idle_poll_measurements["claim_calls_before_append"] >= 1
    assert idle_poll_measurements["empty_claim_calls_before_append"] >= 1
    assert idle_poll_measurements["dispatcher_running"] is True
    assert idle_poll["aggregate"]["timings"]["append_to_claim"]["count"] == 1
    assert idle_poll["aggregate"]["correctness"]["assertions"][
        "one_post_commit_wake_hint"
    ] is True
    assert idle_poll["aggregate"]["correctness"]["assertions"][
        "wake_hint_before_producer_return"
    ] is True

    private = workloads["private_event_durable_quiescence"]
    private_measurements = private["repetitions"][0]["measurements"]
    assert private_measurements["database_counts"] == {
        "external_order_parent": 3,
        "fill_ledger": 0,
        "order_event_stream": 3,
        "order_execution_state": 3,
        "order_observation_audit": 3,
        "order_parent": 3,
    }
    assert private_measurements["retained_coid_locks"] == 0
    assert private_measurements["retained_follow_up_claims"] == 0

    recovery = workloads["restart_recovery"]
    recovery_measurements = recovery["repetitions"][0]["measurements"]
    assert recovery_measurements["stale_messages_dropped"] == 1
    assert recovery_measurements["user_feed_phase"] == "live"
    assert recovery_measurements["pending_authoritative_parent_entries"] == 2
    assert recovery_measurements["pending_authoritative_live_orders"] == 2
    assert recovery_measurements["retained_generation_inflight"] == 0


def test_database_baseline_requires_at_least_five_repetitions() -> None:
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
    assert "baseline profile requires at least five repetitions" in (
        completed.stderr
    )


def test_database_baseline_refuses_production_postgres_port() -> None:
    environment = os.environ.copy()
    environment["COINBASE_TEST_DB_HOST"] = "127.0.0.1"
    environment["COINBASE_TEST_DB_PORT"] = "5432"
    completed = subprocess.run(
        [
            sys.executable,
            str(RUNNER),
            "--profile",
            "smoke",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert completed.returncode != 0
    assert "refusing production PostgreSQL port 5432" in completed.stderr


def test_database_performance_source_keeps_exchange_and_db_guards() -> None:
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
    launcher_source = LAUNCHER.read_text(encoding="utf-8")

    assert "external.coinbase_client" not in imported_modules
    assert "CoinbaseClient(" not in source
    assert "RESTClient(" not in source
    assert "stress_cancel_pipeline" in source
    assert "test_database.sh\" start" in launcher_source
    assert "python3.14" in launcher_source
    assert LAUNCHER.stat().st_mode & stat.S_IXUSR
