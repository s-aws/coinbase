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
NODE_BOOTSTRAP_SCRIPT = PROJECT_ROOT / "scripts" / "bootstrap_node_toolchain.sh"
NODE_CHECKSUMS = PROJECT_ROOT / "scripts" / "node_toolchain_checksums.sha256"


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
        NODE_BOOTSTRAP_SCRIPT,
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
    node_bootstrap = '"${project_root}/scripts/bootstrap_node_toolchain.sh"'
    assert node_bootstrap in setup_source
    assert setup_source.index(node_bootstrap) < setup_source.index(
        f"{canonical} bootstrap"
    )
    assert f"{canonical} bootstrap" in setup_source
    assert f"{canonical} validate" in release_source
    assert f"{canonical} verify" in deployment_source
    assert "vite dev" not in setup_source + release_source + deployment_source


def test_node_toolchain_bootstrap_reuses_an_exact_existing_toolchain(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for command, version in (("node", "v26.14.0"), ("npm", "11.21.3")):
        executable = fake_bin / command
        executable.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' '{version}'\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
    install_root = tmp_path / "must-not-be-created"

    result = subprocess.run(
        [str(NODE_BOOTSTRAP_SCRIPT)],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "COINBASE_NODE_TOOLCHAIN_DIR": str(install_root),
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
        },
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Pinned Node toolchain already available" in result.stdout
    assert not install_root.exists()


def test_node_toolchain_bootstrap_pins_verified_user_owned_artifacts() -> None:
    source = NODE_BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    checksums = {
        line.split()[1]: line.split()[0]
        for line in NODE_CHECKSUMS.read_text(encoding="utf-8").splitlines()
    }

    assert checksums == {
        "node-v26.14.0-linux-arm64.tar.xz": (
            "99064162db575e6a4cf77a6c34ea278b41d535808078766ec6ebd833915e872b"
        ),
        "node-v26.14.0-linux-x64.tar.xz": (
            "9d71dc178e15eb59247e7acfc863b1ad501d0c8feffbec81ff775d43cfb0e8f1"
        ),
        "libatomic-14.4.1-5.el10_3.aarch64.rpm": (
            "850e27b1e9668a82d2c6dc13558e0a17317d768410253c1a8fbdf325e3007c65"
        ),
        "libatomic-14.4.1-5.el10_3.x86_64.rpm": (
            "f07cbc3856b4e60225fe76ccde4642fdf5bbb3b1a10578e3b880cc16d05608b5"
        ),
    }
    assert "https://nodejs.org/dist/" in source
    assert "https://download.rockylinux.org/" in source
    assert "sha256sum --check --strict" in source
    assert "rpmkeys --checksig --verbose" in source
    assert "COINBASE_NODE_TOOLCHAIN_DIR" in source
    assert all(
        not line.lstrip().startswith(("sudo ", "dnf ", "apt "))
        for line in source.splitlines()
    )


def test_frontend_preflight_discovers_bootstrapped_project_toolchain(
    tmp_path: Path,
) -> None:
    toolchain_bin = tmp_path / "toolchain" / "bin"
    toolchain_bin.mkdir(parents=True)
    for command, version in (("node", "v26.14.0"), ("npm", "11.21.3")):
        executable = toolchain_bin / command
        executable.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' '{version}'\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)

    result = subprocess.run(
        [str(FRONTEND_SCRIPT), "preflight"],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "COINBASE_NODE_TOOLCHAIN_DIR": str(toolchain_bin.parent),
            "PATH": os.environ["PATH"],
        },
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Operator console toolchain ready" in result.stdout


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
