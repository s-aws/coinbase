"""Regression contracts for non-destructive deployment automation."""

from __future__ import annotations

import json
import os
import signal
import shutil
import stat
import subprocess
import sys
import time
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
PERFORMANCE_GATE_SCRIPT = PROJECT_ROOT / "scripts" / "run_performance_gate.sh"
OPERATOR_ACCESS_SCRIPT = (
    PROJECT_ROOT / "scripts" / "configure_operator_access.sh"
)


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
        PERFORMANCE_GATE_SCRIPT,
        OPERATOR_ACCESS_SCRIPT,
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
    assert "run_performance_gate.sh" not in source


def test_runtime_deployment_reuses_canonical_paths_and_stays_foreground():
    source = DEPLOY_SCRIPT.read_text(encoding="utf-8")

    assert 'cd "${project_root}"' in source
    assert '"${project_root}/scripts/validate_release.sh"' in source
    assert '"${project_root}/scripts/run_performance_gate.sh"' in source
    assert '"${project_root}/scripts/operator_console.sh" verify' in source
    assert '"${project_root}/scripts/bootstrap_runtime_database.sh"' in source
    assert '"${python_bin}" -m main &' in source
    assert 'wait "${engine_pid}"' in source
    assert "ENGINE_START_PAUSED=true" in source
    assert "DISABLE_RECONCILER" not in source
    assert "runtime_healthcheck.py" in source
    assert "operator_console_healthcheck.py" in source
    assert "DEPLOYMENT_CONSOLE_HEALTHCHECK_URL" in source
    assert 'source "${operator_access_file}"' in source
    assert 'configure_operator_access.sh" --check' in source
    assert "OPERATOR_INTERNAL_HEALTH_TOKEN" in source
    assert 'DASHBOARD_SERVER_HOST}" == "127.0.0.1"' in source
    assert source.count("assert_no_running_dashboard") >= 3
    assert "__dangerous_delete_all_tables__" not in source
    assert "admin_resume" not in source
    assert "git push" not in source
    assert "nohup" not in source
    assert "--confirm-target" not in source
    assert "--close" in source
    assert "--conflict-exit-code" in source
    assert "COINBASE_DEPLOYMENT_LOCK_SUPERVISED" in source
    assert 'exec 9>"${lock_file}"' not in source

    release_position = source.index(
        '"${project_root}/scripts/validate_release.sh"'
    )
    performance_position = source.index(
        '"${project_root}/scripts/run_performance_gate.sh"'
    )
    bootstrap_position = source.index(
        '"${project_root}/scripts/bootstrap_runtime_database.sh"'
    )
    runtime_position = source.index('"${python_bin}" -m main &')
    assert (
        release_position
        < performance_position
        < bootstrap_position
        < runtime_position
    )

    bootstrap_source = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    assert 'cd "${project_root}"' in bootstrap_source


def test_runtime_deployment_lock_is_not_inherited_by_preflight_daemon(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    python_bin = project / ".venv" / "bin" / "python3.14"
    local_dir = project / ".local"
    runtime_dir = tmp_path / "runtime"
    scripts.mkdir(parents=True)
    python_bin.parent.mkdir(parents=True)
    local_dir.mkdir()
    runtime_dir.mkdir()

    deployment = scripts / DEPLOY_SCRIPT.name
    shutil.copy2(DEPLOY_SCRIPT, deployment)
    python_bin.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "-c" ]]; then
    exit 0
fi
exit 1
""",
        encoding="utf-8",
    )
    python_bin.chmod(0o755)

    daemon_pids = tmp_path / "daemon-pids"
    verify_started = tmp_path / "verify-started"
    verify_release = tmp_path / "verify-release"
    helper_sources = {
        "configure_operator_access.sh": "#!/usr/bin/env bash\nexit 0\n",
        "validate_release.sh": "#!/usr/bin/env bash\nexit 0\n",
        "run_performance_gate.sh": f"""#!/usr/bin/env bash
set -euo pipefail
sleep 60 </dev/null >/dev/null 2>&1 &
printf '%s\\n' "$!" >>{daemon_pids!s}
""",
        "operator_console.sh": f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${{FAKE_BLOCK_VERIFY:-}}" == "1" ]]; then
    : >{verify_started!s}
    while [[ ! -e {verify_release!s} ]]; do
        sleep 0.01
    done
fi
exit 42
""",
        "bootstrap_runtime_database.sh": "#!/usr/bin/env bash\nexit 0\n",
    }
    for name, source in helper_sources.items():
        helper = scripts / name
        helper.write_text(source, encoding="utf-8")
        helper.chmod(0o755)

    (local_dir / "operator-access.env").write_text(
        "\n".join(
            (
                "DASHBOARD_SERVER_HOST=127.0.0.1",
                "DASHBOARD_SERVER_PORT=8765",
                "OPERATOR_ALLOWED_TAILSCALE_LOGINS=operator@example.test",
                "OPERATOR_ALLOWED_ORIGINS=https://operator.example.test",
                "",
            )
        ),
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "COINBASE_API_KEY": "test-api-key",
        "COINBASE_API_SECRET": "test-api-secret",
        "DEPLOYMENT_HEALTH_TIMEOUT_SECONDS": "1",
        "FAKE_BLOCK_VERIFY": "1",
        "OPERATOR_INTERNAL_HEALTH_TOKEN": "x" * 32,
        "XDG_RUNTIME_DIR": str(runtime_dir),
    }
    lock_file = runtime_dir / f"coinbase-engine-deployment-{os.getuid()}.lock"
    daemon_process_ids: list[int] = []
    first = subprocess.Popen(
        [str(deployment)],
        cwd=project,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 5
        while not verify_started.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert verify_started.exists(), "first deployment never reached verify"

        conflict_environment = {**environment, "FAKE_BLOCK_VERIFY": "0"}
        conflict = subprocess.run(
            [str(deployment)],
            cwd=project,
            env=conflict_environment,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert conflict.returncode != 0
        assert "another runtime deployment launcher holds" in conflict.stderr

        verify_release.touch()
        _, first_stderr = first.communicate(timeout=5)
        assert first.returncode == 42, first_stderr
        daemon_process_ids = [
            int(value)
            for value in daemon_pids.read_text(encoding="utf-8").splitlines()
        ]
        assert len(daemon_process_ids) == 1
        inherited_targets = {
            os.readlink(file_descriptor)
            for file_descriptor in Path(
                f"/proc/{daemon_process_ids[0]}/fd"
            ).iterdir()
        }
        assert str(lock_file) not in inherited_targets

        later = subprocess.run(
            [str(deployment)],
            cwd=project,
            env=conflict_environment,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert later.returncode == 42, later.stderr
        assert "another runtime deployment launcher holds" not in later.stderr
        daemon_process_ids = [
            int(value)
            for value in daemon_pids.read_text(encoding="utf-8").splitlines()
        ]
        assert len(daemon_process_ids) == 2
    finally:
        if first.poll() is None:
            verify_release.touch()
            first.terminate()
            first.communicate(timeout=5)
        if daemon_pids.exists():
            daemon_process_ids = [
                int(value)
                for value in daemon_pids.read_text(encoding="utf-8").splitlines()
            ]
        for process_id in daemon_process_ids:
            try:
                os.kill(process_id, signal.SIGTERM)
            except ProcessLookupError:
                pass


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
    assert '"${project_root}/scripts/configure_operator_access.sh"' in (
        setup_source
    )
    assert "vite dev" not in setup_source + release_source + deployment_source


def test_operator_access_setup_is_private_persistent_and_funnel_free() -> None:
    source = OPERATOR_ACCESS_SCRIPT.read_text(encoding="utf-8")

    assert 'tailscale serve --bg --yes "${dashboard_port}"' in source
    assert "tailscale debug localapi GET /localapi/v0/serve-config" in source
    assert 'document.get("AllowFunnel")' in source
    assert "tailscale funnel --bg" not in source
    assert 'expected_proxy="http://127.0.0.1:${dashboard_port}"' in source
    assert '.local/operator-access.env' in source
    assert 'chmod 600 "${temporary_file}"' in source
    assert "OPERATOR_ALLOWED_TAILSCALE_LOGINS" in source
    assert "OPERATOR_ALLOWED_ORIGINS" in source


def test_operator_access_setup_applies_once_and_rechecks_persisted_state(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    scripts = project / "scripts"
    fake_bin = tmp_path / "bin"
    scripts.mkdir(parents=True)
    fake_bin.mkdir()
    script = scripts / OPERATOR_ACCESS_SCRIPT.name
    shutil.copy2(OPERATOR_ACCESS_SCRIPT, script)

    state_file = tmp_path / "serve-enabled"
    funnel_state_file = tmp_path / "funnel-enabled"
    operator_state_file = tmp_path / "operator-enabled"
    call_log = tmp_path / "tailscale-calls"
    tailscale = fake_bin / "tailscale"
    tailscale.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >>"${FAKE_TAILSCALE_LOG}"
if [[ "$*" == "status --json" ]]; then
    printf '%s\\n' '{"Self":{"Online":true,"DNSName":"coinbase-base.tail08d4ab.ts.net.","UserID":7,"TailscaleIPs":["100.67.27.6"]},"User":{"7":{"LoginName":"owner@example.test"}}}'
elif [[ "$*" == "debug prefs" ]]; then
    if [[ -e "${FAKE_TAILSCALE_OPERATOR_STATE}" ]]; then
        printf '{"OperatorUser":"%s"}\n' "$(id -un)"
    else
        printf '%s\n' '{"OperatorUser":null}'
    fi
elif [[ "$1" == "set" && "${2:-}" == --operator=* ]]; then
    : >"${FAKE_TAILSCALE_OPERATOR_STATE}"
elif [[ "$*" == "debug localapi GET /localapi/v0/serve-config" ]]; then
    if [[ -e "${FAKE_TAILSCALE_FUNNEL_STATE}" ]]; then
        printf '%s\\n' '{"AllowFunnel":{"coinbase-base.tail08d4ab.ts.net:443":true}}'
    else
        printf '%s\\n' '{"Web":{"coinbase-base.tail08d4ab.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8765"}}}}}'
    fi
elif [[ "$*" == "serve status --json" ]]; then
    if [[ -e "${FAKE_TAILSCALE_STATE}" ]]; then
        printf '%s\\n' '{"Web":{"coinbase-base.tail08d4ab.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8765"}}}}}'
    else
        printf '%s\\n' '{}'
    fi
elif [[ "$*" == "serve --bg --yes 8765" ]]; then
    if [[ ! -e "${FAKE_TAILSCALE_OPERATOR_STATE}" ]]; then
        printf '%s\n' 'Access denied: serve config denied' >&2
        exit 1
    fi
    : >"${FAKE_TAILSCALE_STATE}"
else
    printf 'unexpected fake tailscale call: %s\\n' "$*" >&2
    exit 2
fi
""",
        encoding="utf-8",
    )
    tailscale.chmod(0o755)
    sudo = fake_bin / "sudo"
    sudo.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nexec \"$@\"\n",
        encoding="utf-8",
    )
    sudo.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "VENV_DIR": str(PROJECT_ROOT / ".venv"),
        "FAKE_TAILSCALE_STATE": str(state_file),
        "FAKE_TAILSCALE_FUNNEL_STATE": str(funnel_state_file),
        "FAKE_TAILSCALE_OPERATOR_STATE": str(operator_state_file),
        "FAKE_TAILSCALE_LOG": str(call_log),
        "OPERATOR_TAILSCALE_LOGIN": "operator@example.test",
    }

    for arguments in ((), (), ("--check",)):
        result = subprocess.run(
            [str(script), *arguments],
            cwd=project,
            env=environment,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "Operator access ready" in result.stdout

    access_file = project / ".local" / "operator-access.env"
    assert stat.S_IMODE(access_file.stat().st_mode) == 0o600
    access_source = access_file.read_text(encoding="utf-8")
    assert "DASHBOARD_SERVER_HOST=127.0.0.1" in access_source
    assert "OPERATOR_ALLOWED_TAILSCALE_LOGINS=operator@example.test" in (
        access_source
    )
    assert (
        "OPERATOR_ALLOWED_ORIGINS=https://coinbase-base.tail08d4ab.ts.net"
        in access_source
    )
    calls = call_log.read_text(encoding="utf-8").splitlines()
    assert sum(call.startswith("set --operator=") for call in calls) == 1
    assert calls.count("serve --bg --yes 8765") == 2

    funnel_state_file.touch()
    funnel_result = subprocess.run(
        [str(script), "--check"],
        cwd=project,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert funnel_result.returncode != 0
    assert "public Funnel exposure is forbidden" in funnel_result.stderr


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
