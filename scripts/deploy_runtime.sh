#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python_bin="${VENV_DIR:-${project_root}/.venv}/bin/python3.14"
healthcheck_script="${project_root}/scripts/runtime_healthcheck.py"
console_healthcheck_script="${project_root}/scripts/operator_console_healthcheck.py"

usage() {
    cat <<'EOF'
Usage:
  ./scripts/deploy_runtime.sh

Validates a clean release, runs the exact reference-host performance gate,
verifies and bootstraps the explicitly selected runtime-database mode, starts
the canonical `python -m main` entry point with admission paused, and waits for
both the dashboard authority and built operator-console assets to report
health. DEPLOYMENT_DATABASE_MODE defaults to `fresh`; set it to exact
`existing` only to preserve and restart a complete populated canonical runtime
database. Remote browser access must first be configured by setup.sh or
scripts/configure_operator_access.sh; deployment verifies the persistent
Tailscale Serve proxy and sources its generated loopback/identity contract.

The launcher remains in the foreground after health succeeds. Run it under a
service/container supervisor for a durable deployment. It never resets data,
resumes trading, places orders, pushes Git commits, or daemonizes itself.
EOF
}

fail() {
    printf 'runtime deployment: %s\n' "$*" >&2
    exit 1
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    usage
    exit 0
fi

[[ "$#" -eq 0 ]] || {
    usage >&2
    fail "this command does not accept arguments"
}

cd "${project_root}"

[[ -x "${python_bin}" ]] || {
    fail "Python 3.14 environment not found; run ./setup.sh first"
}

command -v flock >/dev/null 2>&1 || {
    fail "flock is required to prevent overlapping deployment launchers"
}
runtime_directory="${XDG_RUNTIME_DIR:-/tmp}"
[[ -d "${runtime_directory}" && -w "${runtime_directory}" ]] || {
    fail "runtime lock directory is unavailable: ${runtime_directory}"
}
lock_file="${runtime_directory}/coinbase-engine-deployment-${UID}.lock"
lock_supervisor_marker="${COINBASE_DEPLOYMENT_LOCK_SUPERVISED:-}"
unset COINBASE_DEPLOYMENT_LOCK_SUPERVISED
if [[ -n "${lock_supervisor_marker}" && "${lock_supervisor_marker}" != "${lock_file}" ]]; then
    fail "deployment lock supervisor marker does not match ${lock_file}"
fi
if [[ -z "${lock_supervisor_marker}" ]]; then
    lock_conflict_status=75
    set +e
    COINBASE_DEPLOYMENT_LOCK_SUPERVISED="${lock_file}" flock \
        --exclusive \
        --nonblock \
        --close \
        --conflict-exit-code "${lock_conflict_status}" \
        "${lock_file}" \
        "${project_root}/scripts/deploy_runtime.sh"
    deployment_status=$?
    set -e
    if [[ "${deployment_status}" -eq "${lock_conflict_status}" ]]; then
        fail "another runtime deployment launcher holds ${lock_file}"
    fi
    exit "${deployment_status}"
fi

operator_access_file="${project_root}/.local/operator-access.env"
[[ -r "${operator_access_file}" ]] || {
    fail "operator access is not configured; run ./scripts/configure_operator_access.sh"
}
"${project_root}/scripts/configure_operator_access.sh" --check
# Generated locally with mode 0600 by configure_operator_access.sh.
# shellcheck disable=SC1090
source "${operator_access_file}"
export DASHBOARD_SERVER_HOST DASHBOARD_SERVER_PORT
export OPERATOR_ALLOWED_TAILSCALE_LOGINS OPERATOR_ALLOWED_ORIGINS

if [[ -z "${OPERATOR_INTERNAL_HEALTH_TOKEN:-}" ]]; then
    OPERATOR_INTERNAL_HEALTH_TOKEN="$(
        "${python_bin}" -c 'import secrets; print(secrets.token_urlsafe(32))'
    )"
fi
export OPERATOR_INTERNAL_HEALTH_TOKEN
[[ "${#OPERATOR_INTERNAL_HEALTH_TOKEN}" -ge 32 ]] || {
    fail "OPERATOR_INTERNAL_HEALTH_TOKEN must contain at least 32 characters"
}

for variable_name in COINBASE_API_KEY COINBASE_API_SECRET; do
    [[ -n "${!variable_name:-}" ]] || {
        fail "${variable_name} must be set explicitly and cannot be empty"
    }
done

case "${ENGINE_START_PAUSED:-}" in
    ""|1|true|TRUE|True|yes|YES|Yes|on|ON|On)
        export ENGINE_START_PAUSED=true
        ;;
    0|false|FALSE|False|no|NO|No|off|OFF|Off)
        fail "deployment must start paused; remove the false ENGINE_START_PAUSED value"
        ;;
    *)
        fail "ENGINE_START_PAUSED has an invalid boolean value"
        ;;
esac

[[ "${DASHBOARD_SERVER_HOST}" == "127.0.0.1" ]] || {
    fail "DASHBOARD_SERVER_HOST must be 127.0.0.1"
}

dashboard_port="${DASHBOARD_SERVER_PORT:-8765}"
healthcheck_url="${DEPLOYMENT_HEALTHCHECK_URL:-ws://127.0.0.1:${dashboard_port}}"
console_healthcheck_url="${DEPLOYMENT_CONSOLE_HEALTHCHECK_URL:-http://127.0.0.1:${dashboard_port}/healthz}"
health_timeout="${DEPLOYMENT_HEALTH_TIMEOUT_SECONDS:-60}"
case "${healthcheck_url}" in
    ws://*|wss://*)
        ;;
    *)
        fail "DEPLOYMENT_HEALTHCHECK_URL must use ws:// or wss://"
        ;;
esac
case "${console_healthcheck_url}" in
    http://*|https://*)
        ;;
    *)
        fail "DEPLOYMENT_CONSOLE_HEALTHCHECK_URL must use http:// or https://"
        ;;
esac
"${python_bin}" -c \
    'import math, sys; value = float(sys.argv[1]); raise SystemExit(not math.isfinite(value) or value <= 0)' \
    "${health_timeout}" || {
    fail "DEPLOYMENT_HEALTH_TIMEOUT_SECONDS must be finite and greater than zero"
}

assert_no_running_dashboard() {
    if "${python_bin}" "${console_healthcheck_script}" \
        --url "${console_healthcheck_url}" \
        --timeout-seconds 1 >/dev/null 2>&1; then
        fail "an engine dashboard already responds at ${console_healthcheck_url}"
    fi
}

assert_no_running_dashboard
"${project_root}/scripts/validate_release.sh"
"${project_root}/scripts/run_performance_gate.sh"
"${project_root}/scripts/operator_console.sh" verify
assert_no_running_dashboard
"${project_root}/scripts/bootstrap_runtime_database.sh"

engine_pid=""
cleanup_child() {
    exit_status=$?
    trap - EXIT INT TERM
    if [[ -n "${engine_pid}" ]] && kill -0 "${engine_pid}" 2>/dev/null; then
        printf 'Stopping engine process %s after launcher exit...\n' "${engine_pid}" >&2
        kill -TERM "${engine_pid}" 2>/dev/null || true
        set +e
        wait "${engine_pid}"
        set -e
    fi
    exit "${exit_status}"
}
trap cleanup_child EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf 'Starting canonical runtime paused...\n'
"${python_bin}" -m main &
engine_pid=$!

if ! "${python_bin}" "${healthcheck_script}" \
    --url "${healthcheck_url}" \
    --timeout-seconds "${health_timeout}"; then
    fail "engine did not reach stable PAUSED health"
fi
if ! "${python_bin}" "${console_healthcheck_script}" \
    --url "${console_healthcheck_url}" \
    --timeout-seconds "${health_timeout}"; then
    fail "operator console did not expose verified production assets"
fi

printf 'Runtime is healthy and PAUSED (pid=%s, health=%s, console=%s).\n' \
    "${engine_pid}" "${healthcheck_url}" "${console_healthcheck_url}"
printf 'Launcher remains attached; supervise this foreground process for durability.\n'

set +e
wait "${engine_pid}"
engine_status=$?
set -e
trap - EXIT INT TERM
exit "${engine_status}"
