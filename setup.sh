#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${project_root}"

"${project_root}/scripts/bootstrap_node_toolchain.sh"
"${project_root}/scripts/operator_console.sh" bootstrap

select_python() {
    if [[ -n "${PYTHON_BIN:-}" ]]; then
        command -v "${PYTHON_BIN}" >/dev/null 2>&1 || {
            printf 'PYTHON_BIN=%s was not found.\n' "${PYTHON_BIN}" >&2
            exit 1
        }
        "${PYTHON_BIN}" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 14))' || {
            printf 'PYTHON_BIN must select Python 3.14: %s\n' "${PYTHON_BIN}" >&2
            exit 1
        }
        printf '%s\n' "${PYTHON_BIN}"
        return
    fi
    for candidate in python3.14; do
        if command -v "${candidate}" >/dev/null 2>&1; then
            if "${candidate}" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 14))'; then
                printf '%s\n' "${candidate}"
                return
            fi
        fi
    done
    printf 'Python 3.14 is required.\n' >&2
    exit 1
}

python_bin="$(select_python)"
venv_dir="${VENV_DIR:-${project_root}/.venv}"

if [[ -e "${venv_dir}" && ! -x "${venv_dir}/bin/python3.14" ]]; then
    printf 'Existing virtual environment is not Python 3.14: %s\n' "${venv_dir}" >&2
    printf 'Remove it or choose a new path with VENV_DIR before rerunning setup.\n' >&2
    exit 1
fi

if [[ -x "${venv_dir}/bin/python3.14" ]]; then
    if ! "${venv_dir}/bin/python3.14" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 14))'; then
        printf 'Existing virtual environment does not use Python 3.14: %s\n' "${venv_dir}" >&2
        printf 'Remove it or choose a new path with VENV_DIR before rerunning setup.\n' >&2
        exit 1
    fi
else
    "${python_bin}" -m venv "${venv_dir}"
fi

ln -sfn python3.14 "${venv_dir}/bin/python"
ln -sfn python3.14 "${venv_dir}/bin/python3"

"${venv_dir}/bin/python3.14" -m pip install --upgrade pip
"${venv_dir}/bin/python3.14" -m pip install -e .
"${venv_dir}/bin/python3.14" -m pip install -r tests/requirements.txt

"${project_root}/scripts/test_database.sh" start

COINBASE_DB_HOST="${COINBASE_TEST_DB_HOST:-127.0.0.1}" \
COINBASE_DB_PORT="${COINBASE_TEST_DB_PORT:-9876}" \
COINBASE_DB_NAME="${COINBASE_TEST_DB_NAME:-postgres}" \
COINBASE_DB_USER="${COINBASE_TEST_DB_USER:-postgres}" \
COINBASE_DB_PASSWORD="${COINBASE_TEST_DB_PASSWORD:-postgres}" \
    "${venv_dir}/bin/python3.14" -m database.schema

case "${OPERATOR_ACCESS_SETUP:-auto}" in
    auto)
        if command -v tailscale >/dev/null 2>&1 \
            && tailscale status --json 2>/dev/null \
                | "${venv_dir}/bin/python3.14" -c '
import json, sys
status = json.load(sys.stdin)
raise SystemExit(not bool((status.get("Self") or {}).get("Online")))
'; then
            "${project_root}/scripts/configure_operator_access.sh"
        else
            printf 'Tailscale is unavailable; remote operator access was not configured.\n'
            printf 'Run scripts/configure_operator_access.sh after joining the tailnet.\n'
        fi
        ;;
    required)
        "${project_root}/scripts/configure_operator_access.sh"
        ;;
    skip)
        printf 'Remote operator access setup explicitly skipped.\n'
        ;;
    *)
        printf 'OPERATOR_ACCESS_SETUP must be auto, required, or skip.\n' >&2
        exit 1
        ;;
esac

printf '\nSetup complete.\n'
printf 'Frontend validation: %s/scripts/operator_console.sh validate\n' "${project_root}"
printf 'Run tests: %s/scripts/run_tests.sh\n' "${project_root}"
printf 'Validate a clean release: %s/scripts/validate_release.sh\n' "${project_root}"
printf 'After setting runtime DB/API variables, deploy paused: %s/scripts/deploy_runtime.sh\n' "${project_root}"
printf 'Database-only preparation: %s/scripts/bootstrap_runtime_database.sh\n' "${project_root}"
printf 'Operator access check: %s/scripts/configure_operator_access.sh --check\n' "${project_root}"
