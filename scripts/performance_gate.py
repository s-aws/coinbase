#!/usr/bin/env python3
"""Evaluate exact reference-host performance reports against fixed budgets."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.performance_reporting import (  # noqa: E402
    REPORT_SCHEMA,
    serialize_report,
    write_report,
)


GATE_SCHEMA = "performance-gate/v1"
BUDGET_SCHEMA = "performance-budgets/v1"
MAX_JSON_BYTES = 2 * 1024 * 1024
REPORT_ROLES = ("no_database", "database")
ENVIRONMENT_EQUALS = frozenset({
    "cpu_count",
    "cpu_model",
    "machine",
    "python_implementation",
    "python_version",
})
ENVIRONMENT_PREFIXES = frozenset({"platform"})
MEASUREMENT_EXACT = {"exchange_calls": 0}
RESOURCE_EXACT = {"fd_growth": 0, "thread_growth": 0}


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key is forbidden: {key}")
        result[key] = value
    return result


def load_json_object(path: Path) -> dict[str, Any]:
    """Load one bounded, finite JSON object and reject duplicate keys."""

    payload = path.read_bytes()
    if len(payload) > MAX_JSON_BYTES:
        raise ValueError(
            f"{path.name} exceeds the {MAX_JSON_BYTES}-byte JSON limit"
        )
    value = json.loads(
        payload.decode("utf-8"),
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as source:
        while chunk := source.read(64 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _empty_violations(value: Any) -> bool:
    return isinstance(value, list) and not value


def _all_assertions_pass(value: Any) -> bool:
    assertions = _mapping(value)
    return bool(assertions) and all(item is True for item in assertions.values())


def _record_mismatch(
    violations: list[str],
    *,
    location: str,
    actual: Any,
    expected: Any,
) -> None:
    if actual != expected:
        violations.append(
            f"{location}: expected {expected!r}, observed {actual!r}"
        )


def _validate_manifest(
    manifest: Mapping[str, Any],
    violations: list[str],
) -> None:
    _record_mismatch(
        violations,
        location="budget_manifest.schema",
        actual=manifest.get("schema"),
        expected=BUDGET_SCHEMA,
    )
    _record_mismatch(
        violations,
        location="budget_manifest.report_schema",
        actual=manifest.get("report_schema"),
        expected=REPORT_SCHEMA,
    )
    _record_mismatch(
        violations,
        location="budget_manifest.profile",
        actual=manifest.get("profile"),
        expected="baseline",
    )
    minimum = manifest.get("minimum_repetitions")
    if (
        not isinstance(minimum, int)
        or isinstance(minimum, bool)
        or minimum < 5
    ):
        violations.append(
            "budget_manifest.minimum_repetitions: expected an integer of at "
            f"least 5, observed {minimum!r}"
        )

    reference = _mapping(manifest.get("reference_environment")) or {}
    equals = _mapping(reference.get("equals"))
    prefixes = _mapping(reference.get("prefixes"))
    if equals is None or set(equals) != ENVIRONMENT_EQUALS:
        violations.append(
            "budget_manifest.reference_environment.equals: expected keys "
            f"{sorted(ENVIRONMENT_EQUALS)!r}"
        )
    if prefixes is None or set(prefixes) != ENVIRONMENT_PREFIXES:
        violations.append(
            "budget_manifest.reference_environment.prefixes: expected keys "
            f"{sorted(ENVIRONMENT_PREFIXES)!r}"
        )
    _record_mismatch(
        violations,
        location="budget_manifest.repetition_measurements_exact",
        actual=manifest.get("repetition_measurements_exact"),
        expected=MEASUREMENT_EXACT,
    )
    _record_mismatch(
        violations,
        location="budget_manifest.resource_exact",
        actual=manifest.get("resource_exact"),
        expected=RESOURCE_EXACT,
    )

    evidence_values = manifest.get("evidence")
    sessions: dict[str, set[str]] = {}
    evidence_hashes: set[str] = set()
    if not isinstance(evidence_values, list):
        violations.append("budget_manifest.evidence: expected a list")
    else:
        for index, evidence_value in enumerate(evidence_values):
            evidence = _mapping(evidence_value)
            if evidence is None:
                violations.append(
                    f"budget_manifest.evidence[{index}]: expected an object"
                )
                continue
            session = evidence.get("session")
            role = evidence.get("report")
            digest = evidence.get("sha256")
            commit = evidence.get("git_commit")
            generated_at = evidence.get("generated_at")
            if not isinstance(session, str) or not session:
                violations.append(
                    f"budget_manifest.evidence[{index}].session: invalid"
                )
            elif role not in REPORT_ROLES:
                violations.append(
                    f"budget_manifest.evidence[{index}].report: invalid"
                )
            else:
                sessions.setdefault(session, set()).add(role)
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)
            ):
                violations.append(
                    f"budget_manifest.evidence[{index}].sha256: invalid"
                )
            else:
                evidence_hashes.add(digest)
            if not isinstance(commit, str) or len(commit) != 40:
                violations.append(
                    f"budget_manifest.evidence[{index}].git_commit: invalid"
                )
            if not isinstance(generated_at, str) or not generated_at:
                violations.append(
                    f"budget_manifest.evidence[{index}].generated_at: invalid"
                )
        paired_sessions = sum(
            roles == set(REPORT_ROLES) for roles in sessions.values()
        )
        if paired_sessions < 3:
            violations.append(
                "budget_manifest.evidence: at least three paired sessions "
                "are required"
            )
        if len(evidence_hashes) != len(evidence_values):
            violations.append(
                "budget_manifest.evidence: report hashes must be unique"
            )

    contracts = _mapping(manifest.get("report_contracts"))
    if contracts is None or set(contracts) != set(REPORT_ROLES):
        violations.append(
            "budget_manifest.report_contracts: expected exactly "
            f"{sorted(REPORT_ROLES)!r}"
        )
        return
    for role, contract_value in contracts.items():
        contract = _mapping(contract_value)
        if contract is None:
            violations.append(
                f"budget_manifest.report_contracts.{role}: expected an object"
            )
            continue
        if not _mapping(contract.get("configuration")):
            violations.append(
                f"budget_manifest.report_contracts.{role}.configuration: "
                "expected a non-empty object"
            )
        workload_contracts = _mapping(contract.get("workloads"))
        if not workload_contracts:
            violations.append(
                f"budget_manifest.report_contracts.{role}.workloads: "
                "expected a non-empty object"
            )
            continue
        for name, workload_value in workload_contracts.items():
            workload = _mapping(workload_value)
            if workload is None:
                violations.append(
                    f"budget_manifest.{role}.{name}: expected an object"
                )
                continue
            if _mapping(workload.get("parameters")) is None:
                violations.append(
                    f"budget_manifest.{role}.{name}.parameters: "
                    "expected an object"
                )
            if not _mapping(workload.get("timing_budgets")):
                violations.append(
                    f"budget_manifest.{role}.{name}.timing_budgets: "
                    "expected a non-empty object"
                )

    database_configuration = _mapping(
        (_mapping(contracts.get("database")) or {}).get("configuration")
    ) or {}
    _record_mismatch(
        violations,
        location="budget_manifest.database.configuration.database_host",
        actual=database_configuration.get("database_host"),
        expected="127.0.0.1",
    )
    _record_mismatch(
        violations,
        location="budget_manifest.database.configuration.database_port",
        actual=database_configuration.get("database_port"),
        expected=9876,
    )
    _record_mismatch(
        violations,
        location="budget_manifest.database.configuration.exchange_access",
        actual=database_configuration.get("exchange_access"),
        expected="disabled",
    )


def _workloads_by_name(
    value: Any,
    *,
    role: str,
    violations: list[str],
) -> dict[str, Mapping[str, Any]]:
    if not isinstance(value, list):
        violations.append(f"{role}.workloads: expected a list")
        return {}
    workloads: dict[str, Mapping[str, Any]] = {}
    for index, candidate in enumerate(value):
        workload = _mapping(candidate)
        if workload is None:
            violations.append(f"{role}.workloads[{index}]: expected an object")
            continue
        name = workload.get("name")
        if not isinstance(name, str) or not name:
            violations.append(
                f"{role}.workloads[{index}].name: expected a non-empty string"
            )
            continue
        if name in workloads:
            violations.append(f"{role}.workloads: duplicate workload {name!r}")
            continue
        workloads[name] = workload
    return workloads


def _validate_repetition(
    *,
    role: str,
    workload_name: str,
    repetition: Mapping[str, Any],
    expected_index: int,
    measurement_exact: Mapping[str, Any],
    resource_exact: Mapping[str, Any],
    violations: list[str],
) -> None:
    location = f"{role}.{workload_name}.repetitions[{expected_index - 1}]"
    _record_mismatch(
        violations,
        location=f"{location}.repetition",
        actual=repetition.get("repetition"),
        expected=expected_index,
    )
    correctness = _mapping(repetition.get("correctness"))
    if correctness is None:
        violations.append(f"{location}.correctness: expected an object")
    else:
        _record_mismatch(
            violations,
            location=f"{location}.correctness.passed",
            actual=correctness.get("passed"),
            expected=True,
        )
        if not _all_assertions_pass(correctness.get("assertions")):
            violations.append(
                f"{location}.correctness.assertions: every assertion must pass"
            )

    measurements = _mapping(repetition.get("measurements"))
    if measurements is None:
        violations.append(f"{location}.measurements: expected an object")
    else:
        for name, expected in measurement_exact.items():
            _record_mismatch(
                violations,
                location=f"{location}.measurements.{name}",
                actual=measurements.get(name),
                expected=expected,
            )

    resources = _mapping(repetition.get("resources"))
    if resources is None:
        violations.append(f"{location}.resources: expected an object")
    else:
        for name, expected in resource_exact.items():
            _record_mismatch(
                violations,
                location=f"{location}.resources.{name}",
                actual=resources.get(name),
                expected=expected,
            )


def _validate_timing_budget(
    *,
    role: str,
    workload_name: str,
    timing_name: str,
    budget: Any,
    aggregate_timings: Mapping[str, Any],
    metrics: list[dict[str, Any]],
    violations: list[str],
) -> None:
    location = f"{role}.{workload_name}.aggregate.timings.{timing_name}"
    budget_object = _mapping(budget)
    if budget_object is None:
        violations.append(f"budget.{role}.{workload_name}.{timing_name}: invalid")
        return
    statistic = budget_object.get("statistic")
    unit = budget_object.get("unit")
    maximum = _finite_number(budget_object.get("maximum"))
    if not isinstance(statistic, str) or not statistic:
        violations.append(
            f"budget.{role}.{workload_name}.{timing_name}.statistic: invalid"
        )
        return
    if not isinstance(unit, str) or not unit:
        violations.append(
            f"budget.{role}.{workload_name}.{timing_name}.unit: invalid"
        )
        return
    if maximum is None or maximum < 0:
        violations.append(
            f"budget.{role}.{workload_name}.{timing_name}.maximum: invalid"
        )
        return

    summary = _mapping(aggregate_timings.get(timing_name))
    observed: float | None = None
    metric_status = "fail"
    if summary is None:
        violations.append(f"{location}: expected an object")
    else:
        _record_mismatch(
            violations,
            location=f"{location}.unit",
            actual=summary.get("unit"),
            expected=unit,
        )
        observed = _finite_number(summary.get(statistic))
        if observed is None:
            violations.append(f"{location}.{statistic}: expected a finite number")
        elif observed > maximum:
            violations.append(
                f"{location}.{statistic}: {observed} {unit} exceeds "
                f"{maximum} {unit}"
            )
        elif summary.get("unit") == unit:
            metric_status = "pass"

    metrics.append({
        "report": role,
        "workload": workload_name,
        "timing": timing_name,
        "statistic": statistic,
        "unit": unit,
        "observed": observed,
        "maximum": maximum,
        "status": metric_status,
    })


def _validate_report(
    *,
    role: str,
    report: Mapping[str, Any],
    contract: Mapping[str, Any],
    manifest: Mapping[str, Any],
    expected_git_commit: str,
    metrics: list[dict[str, Any]],
    violations: list[str],
) -> None:
    _record_mismatch(
        violations,
        location=f"{role}.schema",
        actual=report.get("schema"),
        expected=manifest.get("report_schema"),
    )
    _record_mismatch(
        violations,
        location=f"{role}.status",
        actual=report.get("status"),
        expected="pass",
    )
    _record_mismatch(
        violations,
        location=f"{role}.profile",
        actual=report.get("profile"),
        expected=manifest.get("profile"),
    )
    if not _empty_violations(report.get("violations")):
        violations.append(f"{role}.violations: expected an empty list")

    repetitions = report.get("repetitions")
    minimum_repetitions = manifest.get("minimum_repetitions")
    if (
        not isinstance(repetitions, int)
        or isinstance(repetitions, bool)
        or not isinstance(minimum_repetitions, int)
        or isinstance(minimum_repetitions, bool)
        or repetitions < minimum_repetitions
    ):
        violations.append(
            f"{role}.repetitions: expected at least {minimum_repetitions!r}, "
            f"observed {repetitions!r}"
        )
    contract_configuration = _mapping(contract.get("configuration")) or {}
    _record_mismatch(
        violations,
        location=f"{role}.repetitions",
        actual=repetitions,
        expected=contract_configuration.get("repetitions"),
    )

    environment = _mapping(report.get("environment"))
    if environment is None:
        violations.append(f"{role}.environment: expected an object")
    else:
        _record_mismatch(
            violations,
            location=f"{role}.environment.git_commit",
            actual=environment.get("git_commit"),
            expected=expected_git_commit,
        )
        _record_mismatch(
            violations,
            location=f"{role}.environment.git_dirty",
            actual=environment.get("git_dirty"),
            expected=False,
        )
        _record_mismatch(
            violations,
            location=f"{role}.environment.git_dirty_path_count",
            actual=environment.get("git_dirty_path_count"),
            expected=0,
        )
        reference = _mapping(manifest.get("reference_environment")) or {}
        equals = _mapping(reference.get("equals")) or {}
        prefixes = _mapping(reference.get("prefixes")) or {}
        for name, expected in equals.items():
            _record_mismatch(
                violations,
                location=f"{role}.environment.{name}",
                actual=environment.get(name),
                expected=expected,
            )
        for name, prefix in prefixes.items():
            actual = environment.get(name)
            if (
                not isinstance(prefix, str)
                or not isinstance(actual, str)
                or not actual.startswith(prefix)
            ):
                violations.append(
                    f"{role}.environment.{name}: expected prefix "
                    f"{prefix!r}, observed {actual!r}"
                )

    _record_mismatch(
        violations,
        location=f"{role}.configuration",
        actual=report.get("configuration"),
        expected=contract_configuration,
    )

    workload_contracts = _mapping(contract.get("workloads")) or {}
    workloads = _workloads_by_name(
        report.get("workloads"),
        role=role,
        violations=violations,
    )
    if set(workloads) != set(workload_contracts):
        violations.append(
            f"{role}.workloads: expected names {sorted(workload_contracts)!r}, "
            f"observed {sorted(workloads)!r}"
        )

    measurement_exact = (
        _mapping(manifest.get("repetition_measurements_exact")) or {}
    )
    resource_exact = _mapping(manifest.get("resource_exact")) or {}
    expected_repetitions = repetitions if isinstance(repetitions, int) else 0

    for workload_name, workload_contract_value in workload_contracts.items():
        workload_contract = _mapping(workload_contract_value)
        workload = workloads.get(workload_name)
        if workload_contract is None:
            violations.append(
                f"budget.{role}.{workload_name}: expected an object"
            )
            continue
        if workload is None:
            continue
        _record_mismatch(
            violations,
            location=f"{role}.{workload_name}.status",
            actual=workload.get("status"),
            expected="pass",
        )
        _record_mismatch(
            violations,
            location=f"{role}.{workload_name}.parameters",
            actual=workload.get("parameters"),
            expected=workload_contract.get("parameters"),
        )
        _record_mismatch(
            violations,
            location=f"{role}.{workload_name}.repetition_count",
            actual=workload.get("repetition_count"),
            expected=expected_repetitions,
        )
        if not _empty_violations(workload.get("violations")):
            violations.append(
                f"{role}.{workload_name}.violations: expected an empty list"
            )

        repetition_values = workload.get("repetitions")
        if not isinstance(repetition_values, list):
            violations.append(
                f"{role}.{workload_name}.repetitions: expected a list"
            )
        else:
            if len(repetition_values) != expected_repetitions:
                violations.append(
                    f"{role}.{workload_name}.repetitions: expected "
                    f"{expected_repetitions}, observed {len(repetition_values)}"
                )
            for index, repetition_value in enumerate(repetition_values, start=1):
                repetition = _mapping(repetition_value)
                if repetition is None:
                    violations.append(
                        f"{role}.{workload_name}.repetitions[{index - 1}]: "
                        "expected an object"
                    )
                    continue
                _validate_repetition(
                    role=role,
                    workload_name=workload_name,
                    repetition=repetition,
                    expected_index=index,
                    measurement_exact=measurement_exact,
                    resource_exact=resource_exact,
                    violations=violations,
                )

        aggregate = _mapping(workload.get("aggregate"))
        aggregate_timings: Mapping[str, Any] = {}
        if aggregate is None:
            violations.append(
                f"{role}.{workload_name}.aggregate: expected an object"
            )
        else:
            correctness = _mapping(aggregate.get("correctness"))
            if correctness is None:
                violations.append(
                    f"{role}.{workload_name}.aggregate.correctness: "
                    "expected an object"
                )
            else:
                _record_mismatch(
                    violations,
                    location=(
                        f"{role}.{workload_name}.aggregate.correctness.passed"
                    ),
                    actual=correctness.get("passed"),
                    expected=True,
                )
                if not _all_assertions_pass(correctness.get("assertions")):
                    violations.append(
                        f"{role}.{workload_name}.aggregate.correctness."
                        "assertions: every assertion must pass"
                    )
            aggregate_resources = _mapping(aggregate.get("resources")) or {}
            for resource_name, expected in resource_exact.items():
                summary = _mapping(aggregate_resources.get(resource_name))
                if summary is None:
                    violations.append(
                        f"{role}.{workload_name}.aggregate.resources."
                        f"{resource_name}: expected an object"
                    )
                else:
                    _record_mismatch(
                        violations,
                        location=(
                            f"{role}.{workload_name}.aggregate.resources."
                            f"{resource_name}.maximum"
                        ),
                        actual=summary.get("maximum"),
                        expected=expected,
                    )
            aggregate_timings = _mapping(aggregate.get("timings")) or {}

        timing_budgets = _mapping(workload_contract.get("timing_budgets")) or {}
        for timing_name, budget in timing_budgets.items():
            _validate_timing_budget(
                role=role,
                workload_name=workload_name,
                timing_name=timing_name,
                budget=budget,
                aggregate_timings=aggregate_timings,
                metrics=metrics,
                violations=violations,
            )


def evaluate_performance_gate(
    *,
    manifest: Mapping[str, Any],
    reports: Mapping[str, Mapping[str, Any]],
    expected_git_commit: str,
    manifest_sha256: str,
    report_sources: Mapping[str, str] | None = None,
    report_hashes: Mapping[str, str] | None = None,
    initial_violations: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate two baseline reports through one data-driven contract."""

    violations = list(initial_violations or [])
    metrics: list[dict[str, Any]] = []
    _validate_manifest(manifest, violations)
    contracts = _mapping(manifest.get("report_contracts")) or {}

    summaries: dict[str, Any] = {}
    for role in REPORT_ROLES:
        report = reports.get(role)
        contract = _mapping(contracts.get(role))
        role_violation_count = len(violations)
        if report is None:
            violations.append(f"{role}: report is unavailable")
        elif contract is None:
            violations.append(f"budget_manifest.{role}: contract is unavailable")
        else:
            _validate_report(
                role=role,
                report=report,
                contract=contract,
                manifest=manifest,
                expected_git_commit=expected_git_commit,
                metrics=metrics,
                violations=violations,
            )
        summaries[role] = {
            "source_name": (report_sources or {}).get(role),
            "sha256": (report_hashes or {}).get(role),
            "git_commit": (
                (_mapping(report.get("environment")) or {}).get("git_commit")
                if report is not None
                else None
            ),
            "status": (
                "pass" if len(violations) == role_violation_count else "fail"
            ),
        }

    result = {
        "schema": GATE_SCHEMA,
        "status": "fail" if violations else "pass",
        "git_commit": expected_git_commit,
        "budget_manifest": {
            "schema": manifest.get("schema"),
            "sha256": manifest_sha256,
        },
        "reports": summaries,
        "metrics": metrics,
        "violations": violations,
    }
    json.dumps(result, allow_nan=False, sort_keys=True)
    return result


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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate exact Stage 10 reference-host reports and emit "
            "performance-gate/v1 JSON."
        ),
    )
    parser.add_argument(
        "--budget-manifest",
        type=Path,
        default=PROJECT_ROOT / "scripts" / "performance_budgets.json",
    )
    parser.add_argument("--no-database-report", type=Path, required=True)
    parser.add_argument("--database-report", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    return parser


def main() -> int:
    args = _build_parser().parse_args()
    project_root = args.project_root.resolve()
    manifest_path = args.budget_manifest.resolve()
    report_paths = {
        "no_database": args.no_database_report.resolve(),
        "database": args.database_report.resolve(),
    }
    initial_violations: list[str] = []
    expected_git_commit = "unknown"
    try:
        expected_git_commit = _git_output(project_root, "rev-parse", "HEAD")
        dirty = _git_output(
            project_root,
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ).splitlines()
        if dirty:
            initial_violations.append(
                "project worktree must be clean; observed "
                f"{len(dirty)} changed path(s)"
            )
    except (OSError, subprocess.SubprocessError) as error:
        initial_violations.append(f"project Git metadata is unavailable: {error}")

    manifest: Mapping[str, Any] = {}
    manifest_digest = "unavailable"
    try:
        manifest = load_json_object(manifest_path)
        manifest_digest = _file_sha256(manifest_path)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        initial_violations.append(f"budget manifest is invalid: {error}")

    reports: dict[str, Mapping[str, Any]] = {}
    report_hashes: dict[str, str] = {}
    report_sources: dict[str, str] = {}
    for role, path in report_paths.items():
        report_sources[role] = path.name
        try:
            reports[role] = load_json_object(path)
            report_hashes[role] = _file_sha256(path)
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
            initial_violations.append(f"{role} report is invalid: {error}")

    result = evaluate_performance_gate(
        manifest=manifest,
        reports=reports,
        expected_git_commit=expected_git_commit,
        manifest_sha256=manifest_digest,
        report_sources=report_sources,
        report_hashes=report_hashes,
        initial_violations=initial_violations,
    )
    if args.output is not None:
        write_report(args.output, result)
    sys.stdout.write(serialize_report(result))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
