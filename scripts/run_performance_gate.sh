#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python_bin="${VENV_DIR:-${project_root}/.venv}/bin/python3.14"
manifest="${project_root}/scripts/performance_budgets.json"
no_database_runner="${project_root}/scripts/run_performance_baseline.sh"
database_runner="${project_root}/scripts/run_performance_database_baseline.sh"
evaluator="${project_root}/scripts/performance_gate.py"
evidence_dir="${project_root}/.local/performance-evidence/gate"

usage() {
    cat <<'EOF'
Usage:
  ./scripts/run_performance_gate.sh

Runs each exact Stage 10 reference-host baseline once, evaluates correctness,
resource, isolation, workload, host, and fixed p95 contracts, and replaces the
bounded latest evidence files under .local/performance-evidence/gate/. The gate
requires a clean checkout and fails without retry. It never contacts Coinbase
or uses the production database.
EOF
}

fail() {
    printf 'performance gate: %s\n' "$*" >&2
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
"${python_bin}" -c \
    'import sys; raise SystemExit(sys.version_info[:2] != (3, 14))' || {
    fail "Python 3.14 is required"
}

git_status="$(git status --porcelain --untracked-files=normal)"
[[ -z "${git_status}" ]] || {
    fail "the project worktree must be clean"
}

mkdir -p "${evidence_dir}"
attempt_dir="$(mktemp -d "${evidence_dir}/.attempt.XXXXXX")"
no_database_temp="${attempt_dir}/latest-no-database.json"
database_temp="${attempt_dir}/latest-database.json"
evaluation_temp="${attempt_dir}/latest-evaluation.json"

cleanup_attempt() {
    rm -f -- "${no_database_temp}" "${database_temp}" "${evaluation_temp}"
    rmdir -- "${attempt_dir}" 2>/dev/null || true
}
trap cleanup_attempt EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export COINBASE_TEST_DB_ROOT="${project_root}/.local/test-postgres"
export COINBASE_TEST_DB_HOST="127.0.0.1"
export COINBASE_TEST_DB_PORT="9876"
export COINBASE_TEST_DB_NAME="postgres"
export COINBASE_TEST_DB_USER="postgres"
export COINBASE_TEST_DB_PASSWORD="postgres"
unset COINBASE_API_KEY COINBASE_API_SECRET
unset COINBASE_DB_HOST COINBASE_DB_PORT COINBASE_DB_NAME
unset COINBASE_DB_USER COINBASE_DB_PASSWORD

printf 'Running no-database reference baseline once...\n' >&2
set +e
"${no_database_runner}" \
    --profile baseline \
    --output "${no_database_temp}" >/dev/null
no_database_status=$?

printf 'Running isolated-database reference baseline once...\n' >&2
"${database_runner}" \
    --profile baseline \
    --output "${database_temp}" >/dev/null
database_status=$?

printf 'Evaluating fixed performance contracts once...\n' >&2
"${python_bin}" "${evaluator}" \
    --budget-manifest "${manifest}" \
    --no-database-report "${no_database_temp}" \
    --database-report "${database_temp}" \
    --output "${evaluation_temp}"
evaluation_status=$?
set -e

if [[ -f "${no_database_temp}" ]]; then
    mv -f -- "${no_database_temp}" "${evidence_dir}/latest-no-database.json"
fi
if [[ -f "${database_temp}" ]]; then
    mv -f -- "${database_temp}" "${evidence_dir}/latest-database.json"
fi
if [[ -f "${evaluation_temp}" ]]; then
    mv -f -- "${evaluation_temp}" "${evidence_dir}/latest-evaluation.json"
fi

if [[ "${no_database_status}" -ne 0 ]]; then
    fail "the no-database baseline failed"
fi
if [[ "${database_status}" -ne 0 ]]; then
    fail "the isolated-database baseline failed"
fi
if [[ "${evaluation_status}" -ne 0 ]]; then
    fail "fixed performance contracts failed"
fi

printf 'Performance gate passed; latest bounded evidence is in %s.\n' \
    "${evidence_dir}"
