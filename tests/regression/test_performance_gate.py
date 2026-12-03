"""Regression contracts for the deploy-only reference-host performance gate."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import stat
import subprocess
import sys

import pytest

from scripts.performance_gate import (
    BUDGET_SCHEMA,
    GATE_SCHEMA,
    evaluate_performance_gate,
    load_json_object,
)


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = PROJECT_ROOT / "scripts" / "performance_budgets.json"
GATE_SCRIPT = PROJECT_ROOT / "scripts" / "run_performance_gate.sh"
EVALUATOR = PROJECT_ROOT / "scripts" / "performance_gate.py"
EXPECTED_COMMIT = "a" * 40


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def _summary(*, unit: str, value: float) -> dict:
    return {
        "unit": unit,
        "count": 5,
        "minimum": value,
        "p50": value,
        "p95": value,
        "p99": value,
        "maximum": value,
        "mean": value,
    }


def _reports(manifest: dict) -> dict[str, dict]:
    reference = manifest["reference_environment"]
    environment = {
        **reference["equals"],
        **{
            name: f"{prefix}reference"
            for name, prefix in reference["prefixes"].items()
        },
        "git_commit": EXPECTED_COMMIT,
        "git_dirty": False,
        "git_dirty_path_count": 0,
    }
    repetitions = manifest["minimum_repetitions"]
    reports: dict[str, dict] = {}
    for role, contract in manifest["report_contracts"].items():
        workloads = []
        for workload_name, workload_contract in contract["workloads"].items():
            timing_summaries = {}
            for timing_name, budget in workload_contract["timing_budgets"].items():
                timing_summaries[timing_name] = _summary(
                    unit=budget["unit"],
                    value=budget["maximum"] / 2,
                )
            resource_summaries = {
                name: _summary(unit="count", value=float(expected))
                for name, expected in manifest["resource_exact"].items()
            }
            repetition_reports = [
                {
                    "repetition": index,
                    "correctness": {
                        "passed": True,
                        "assertions": {"exact_contract": True},
                    },
                    "measurements": dict(
                        manifest["repetition_measurements_exact"]
                    ),
                    "resources": dict(manifest["resource_exact"]),
                }
                for index in range(1, repetitions + 1)
            ]
            workloads.append({
                "name": workload_name,
                "status": "pass",
                "parameters": deepcopy(workload_contract["parameters"]),
                "repetition_count": repetitions,
                "repetitions": repetition_reports,
                "aggregate": {
                    "timings": timing_summaries,
                    "resources": resource_summaries,
                    "correctness": {
                        "passed": True,
                        "assertions": {"exact_contract": True},
                    },
                },
                "violations": [],
            })
        reports[role] = {
            "schema": manifest["report_schema"],
            "status": "pass",
            "profile": manifest["profile"],
            "repetitions": repetitions,
            "environment": deepcopy(environment),
            "configuration": deepcopy(contract["configuration"]),
            "workloads": workloads,
            "violations": [],
        }
    return reports


def _evaluate(manifest: dict, reports: dict[str, dict]) -> dict:
    return evaluate_performance_gate(
        manifest=manifest,
        reports=reports,
        expected_git_commit=EXPECTED_COMMIT,
        manifest_sha256="b" * 64,
        report_sources={
            "no_database": "no-database.json",
            "database": "database.json",
        },
        report_hashes={
            "no_database": "c" * 64,
            "database": "d" * 64,
        },
    )


def _first_workload(reports: dict[str, dict], role: str = "no_database") -> dict:
    return reports[role]["workloads"][0]


def _mutate(reports: dict[str, dict], case: str) -> None:
    report = reports["no_database"]
    workload = _first_workload(reports)
    if case == "dirty":
        report["environment"]["git_dirty"] = True
    elif case == "commit":
        report["environment"]["git_commit"] = "e" * 40
    elif case == "host":
        report["environment"]["cpu_count"] += 1
    elif case == "configuration":
        report["configuration"]["repetitions"] += 1
    elif case == "parameters":
        parameter = next(iter(workload["parameters"]))
        workload["parameters"][parameter] = "drift"
    elif case == "timing":
        timing_name = next(iter(workload["aggregate"]["timings"]))
        maximum = _manifest()["report_contracts"]["no_database"]["workloads"][
            workload["name"]
        ]["timing_budgets"][timing_name]["maximum"]
        workload["aggregate"]["timings"][timing_name]["p95"] = maximum + 0.1
    elif case == "thread_growth":
        workload["repetitions"][0]["resources"]["thread_growth"] = 1
    elif case == "fd_growth":
        workload["repetitions"][0]["resources"]["fd_growth"] = 1
    elif case == "exchange":
        workload["repetitions"][0]["measurements"]["exchange_calls"] = 1
    elif case == "correctness":
        workload["repetitions"][0]["correctness"]["assertions"][
            "exact_contract"
        ] = False
    else:  # pragma: no cover - protects the test helper itself
        raise AssertionError(case)


def test_exact_synthetic_reference_reports_pass_one_evaluator() -> None:
    manifest = _manifest()
    result = _evaluate(manifest, _reports(manifest))

    assert result["schema"] == GATE_SCHEMA
    assert result["status"] == "pass"
    assert result["violations"] == []
    assert result["budget_manifest"] == {
        "schema": BUDGET_SCHEMA,
        "sha256": "b" * 64,
    }
    assert all(metric["status"] == "pass" for metric in result["metrics"])
    assert {summary["status"] for summary in result["reports"].values()} == {
        "pass"
    }


@pytest.mark.parametrize(
    "case",
    (
        "dirty",
        "commit",
        "host",
        "configuration",
        "parameters",
        "timing",
        "thread_growth",
        "fd_growth",
        "exchange",
        "correctness",
    ),
)
def test_gate_fails_closed_on_contract_drift(case: str) -> None:
    manifest = _manifest()
    reports = _reports(manifest)
    _mutate(reports, case)

    result = _evaluate(manifest, reports)

    assert result["status"] == "fail"
    assert result["violations"]
    assert result["reports"]["no_database"]["status"] == "fail"


def test_manifest_records_three_paired_sessions_and_fixed_budgets() -> None:
    manifest = _manifest()

    assert manifest["schema"] == BUDGET_SCHEMA
    assert manifest["report_schema"] == "performance-baseline/v1"
    assert manifest["profile"] == "baseline"
    assert manifest["minimum_repetitions"] == 5
    sessions: dict[str, set[str]] = {}
    hashes = set()
    for evidence in manifest["evidence"]:
        sessions.setdefault(evidence["session"], set()).add(evidence["report"])
        assert re.fullmatch(r"[0-9a-f]{64}", evidence["sha256"])
        hashes.add(evidence["sha256"])
    assert len(sessions) == 3
    assert set(map(frozenset, sessions.values())) == {
        frozenset({"no_database", "database"})
    }
    assert len(hashes) == 6
    assert (
        manifest["report_contracts"]["no_database"]["workloads"]
        ["rest_read_admission"]["timing_budgets"]
        ["rate_limited.end_to_end"]["maximum"]
        == 5.0
    )


def test_bounded_loader_rejects_duplicate_and_non_finite_json(
    tmp_path: Path,
) -> None:
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"value": 1, "value": 2}', encoding="utf-8")
    non_finite = tmp_path / "non-finite.json"
    non_finite.write_text('{"value": NaN}', encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_json_object(duplicate)
    with pytest.raises(ValueError, match="non-finite JSON constant"):
        load_json_object(non_finite)


def test_gate_entrypoints_are_bounded_single_attempt_contracts() -> None:
    assert stat.S_IMODE(GATE_SCRIPT.stat().st_mode) & stat.S_IXUSR
    syntax = subprocess.run(
        ["bash", "-n", str(GATE_SCRIPT)],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert syntax.returncode == 0, syntax.stderr

    shell_help = subprocess.run(
        [str(GATE_SCRIPT), "--help"],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert shell_help.returncode == 0, shell_help.stderr
    assert "Usage:" in shell_help.stdout

    evaluator_help = subprocess.run(
        [sys.executable, str(EVALUATOR), "--help"],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert evaluator_help.returncode == 0, evaluator_help.stderr
    assert GATE_SCHEMA in evaluator_help.stdout

    source = GATE_SCRIPT.read_text(encoding="utf-8")
    assert source.count("/scripts/run_performance_baseline.sh") == 1
    assert source.count("/scripts/run_performance_database_baseline.sh") == 1
    assert "COINBASE_TEST_DB_PORT=\"9876\"" in source
    assert "unset COINBASE_API_KEY COINBASE_API_SECRET" in source
    assert "unset COINBASE_DB_HOST COINBASE_DB_PORT COINBASE_DB_NAME" in source
    assert "sleep " not in source
    assert "while " not in source
    assert "latest-no-database.json" in source
    assert "latest-database.json" in source
    assert "latest-evaluation.json" in source
