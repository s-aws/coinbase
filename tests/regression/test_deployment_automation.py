"""Regression contracts for non-destructive deployment automation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.enums import EngineState, OperatorOutcome
from scripts.runtime_healthcheck import summarize_status, validate_paused_status


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RELEASE_SCRIPT = PROJECT_ROOT / "scripts" / "validate_release.sh"
DEPLOY_SCRIPT = PROJECT_ROOT / "scripts" / "deploy_runtime.sh"
BOOTSTRAP_SCRIPT = PROJECT_ROOT / "scripts" / "bootstrap_runtime_database.sh"
HEALTHCHECK_SCRIPT = PROJECT_ROOT / "scripts" / "runtime_healthcheck.py"
CONSOLE_HEALTHCHECK_SCRIPT = (
    PROJECT_ROOT / "scripts" / "operator_console_healthcheck.py"
)
FRONTEND_SCRIPT = PROJECT_ROOT / "scripts" / "operator_console.sh"


def _paused_payload(**overrides):
    payload = {
        "outcome": OperatorOutcome.SUCCEEDED.value,
        "engine_state": EngineState.PAUSED.value,
        "is_admitting": False,
        "is_stopping": False,
        "startup_pause_pending": False,
        "inflight": {},
        "total_inflight": 0,
        "lifecycle_delivery": {
            "worker_running": True,
            "storage_available": True,
            "status_counts": {
                "PENDING": 0,
                "LEASED": 0,
                "RETRY": 0,
                "DELIVERED": 0,
                "QUARANTINED": 0,
            },
        },
    }
    payload.update(overrides)
    return payload


def test_deployment_scripts_have_valid_entrypoint_help_and_syntax():
    for script in (
        RELEASE_SCRIPT,
        DEPLOY_SCRIPT,
        BOOTSTRAP_SCRIPT,
        FRONTEND_SCRIPT,
    ):
        syntax = subprocess.run(
            ["bash", "-n", str(script)],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert syntax.returncode == 0, syntax.stderr

        help_result = subprocess.run(
            [str(script), "--help"],
            cwd=PROJECT_ROOT,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert help_result.returncode == 0, help_result.stderr
        assert "Usage:" in help_result.stdout

    health_help = subprocess.run(
        [sys.executable, str(HEALTHCHECK_SCRIPT), "--help"],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert health_help.returncode == 0, health_help.stderr
    assert "stable PAUSED health" in health_help.stdout

    console_health_help = subprocess.run(
        [sys.executable, str(CONSOLE_HEALTHCHECK_SCRIPT), "--help"],
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert console_health_help.returncode == 0, console_health_help.stderr
    assert "operator-console static health" in console_health_help.stdout


def test_release_validation_uses_canonical_non_external_gate():
    source = RELEASE_SCRIPT.read_text(encoding="utf-8")

    assert '"${project_root}/scripts/run_tests.sh"' in source
    assert '"${project_root}/scripts/operator_console.sh" validate' in source
    assert '"${project_root}/codex_repo_graph/build_graph.py" --check' in source
    assert "git diff --check" in source
    assert "git status --porcelain=v1 --untracked-files=all" in source
    assert "git push" not in source
    assert "external/" not in source


def test_runtime_deployment_reuses_canonical_paths_and_stays_foreground():
    source = DEPLOY_SCRIPT.read_text(encoding="utf-8")

    assert 'cd "${project_root}"' in source
    assert '"${project_root}/scripts/validate_release.sh"' in source
    assert '"${project_root}/scripts/operator_console.sh" verify' in source
    assert '"${project_root}/scripts/bootstrap_runtime_database.sh"' in source
    assert '"${python_bin}" -m main &' in source
    assert 'wait "${engine_pid}"' in source
    assert "ENGINE_START_PAUSED=true" in source
    assert "DISABLE_RECONCILER" not in source
    assert "runtime_healthcheck.py" in source
    assert "operator_console_healthcheck.py" in source
    assert "DEPLOYMENT_CONSOLE_HEALTHCHECK_URL" in source
    assert source.count("assert_no_running_dashboard") >= 3
    assert "__dangerous_delete_all_tables__" not in source
    assert "admin_resume" not in source
    assert "git push" not in source
    assert "nohup" not in source
    assert "--confirm-target" not in source

    bootstrap_source = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    assert 'cd "${project_root}"' in bootstrap_source


def test_setup_release_and_deployment_share_one_frontend_entrypoint() -> None:
    setup_source = (PROJECT_ROOT / "setup.sh").read_text(encoding="utf-8")
    release_source = RELEASE_SCRIPT.read_text(encoding="utf-8")
    deployment_source = DEPLOY_SCRIPT.read_text(encoding="utf-8")

    canonical = '"${project_root}/scripts/operator_console.sh"'
    assert f"{canonical} bootstrap" in setup_source
    assert f"{canonical} validate" in release_source
    assert f"{canonical} verify" in deployment_source
    assert "vite dev" not in setup_source + release_source + deployment_source


@pytest.mark.parametrize(
    ("node_version", "npm_version", "expected_error"),
    (
        ("v25.0.0", "11.21.3", "Node.js 26.14.0 is required"),
        ("v26.14.0", "10.0.0", "npm 11.21.3 is required"),
    ),
)
def test_frontend_preflight_rejects_wrong_pinned_toolchain(
    tmp_path: Path,
    node_version: str,
    npm_version: str,
    expected_error: str,
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for command, version in (("node", node_version), ("npm", npm_version)):
        executable = fake_bin / command
        executable.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' '{version}'\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)

    result = subprocess.run(
        [str(FRONTEND_SCRIPT), "preflight"],
        cwd=PROJECT_ROOT,
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode != 0
    assert expected_error in result.stderr


def test_frontend_dependency_policy_is_exact_and_locked() -> None:
    package = json.loads((PROJECT_ROOT / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((PROJECT_ROOT / "package-lock.json").read_text(encoding="utf-8"))

    assert package["engines"] == {"node": "26.14.0", "npm": "11.21.3"}
    assert package["packageManager"] == "npm@11.21.3"
    assert all(
        not version.startswith(("^", "~", ">", "<", "*"))
        for version in package["devDependencies"].values()
    )
    assert lock["lockfileVersion"] == 3
    assert lock["packages"][""]["devDependencies"] == package["devDependencies"]


def test_paused_health_requires_closed_admission_and_no_inflight_work():
    payload = _paused_payload()
    status = validate_paused_status(payload)

    assert status == {
        "engine_state": EngineState.PAUSED.value,
        "is_admitting": False,
        "is_stopping": False,
        "startup_pause_pending": False,
        "total_inflight": 0,
        "lifecycle_delivery": payload["lifecycle_delivery"],
    }


@pytest.mark.parametrize(
    "override",
    (
        {"engine_state": EngineState.RUNNING.value},
        {"is_admitting": True},
        {"is_stopping": True},
        {"startup_pause_pending": True},
        {"total_inflight": 1},
        {
            "lifecycle_delivery": {
                "worker_running": False,
                "storage_available": True,
                "status_counts": {"QUARANTINED": 0},
            }
        },
        {
            "lifecycle_delivery": {
                "worker_running": True,
                "storage_available": False,
                "status_counts": {"QUARANTINED": 0},
            }
        },
        {
            "lifecycle_delivery": {
                "worker_running": True,
                "storage_available": True,
                "status_counts": {"QUARANTINED": 1},
            }
        },
    ),
)
def test_paused_health_rejects_unsafe_runtime_state(override):
    with pytest.raises(RuntimeError):
        validate_paused_status(_paused_payload(**override))


def test_status_probe_reports_state_without_opening_admission():
    payload = _paused_payload(engine_state=EngineState.STARTING.value)

    assert summarize_status(json.loads(json.dumps(payload))) == {
        "engine_state": EngineState.STARTING.value,
        "is_admitting": False,
        "is_stopping": False,
        "startup_pause_pending": False,
        "total_inflight": 0,
        "lifecycle_delivery": payload["lifecycle_delivery"],
    }
