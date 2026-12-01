#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
toolchain_root="${COINBASE_NODE_TOOLCHAIN_DIR:-${project_root}/.local/node-toolchain}"
if [[ -x "${toolchain_root}/bin/node" ]]; then
    export PATH="${toolchain_root}/bin:${PATH}"
fi
expected_node="v$(tr -d '[:space:]' < "${project_root}/.node-version")"
expected_npm="$(
    sed -n 's/.*"packageManager": "npm@\([^"]*\)".*/\1/p' \
        "${project_root}/package.json"
)"
python_bin="${VENV_DIR:-${project_root}/.venv}/bin/python3.14"

usage() {
    cat <<'EOF'
Usage:
  ./scripts/operator_console.sh preflight
  ./scripts/operator_console.sh bootstrap
  ./scripts/operator_console.sh validate
  ./scripts/operator_console.sh verify

Checks the pinned Node/npm toolchain, installs exactly package-lock.json with
npm ci, validates generated protocol declarations, lints, typechecks, tests,
builds, and verifies production assets. The Vite development server is never
used by validation or deployment.
EOF
}

fail() {
    printf 'operator console: %s\n' "$*" >&2
    exit 1
}

check_toolchain() {
    [[ -n "${expected_npm}" ]] || {
        fail "package.json does not declare the pinned npm version"
    }
    command -v node >/dev/null 2>&1 || {
        fail "Node.js ${expected_node#v} is required; install the pinned Linux prerequisite from .node-version"
    }
    command -v npm >/dev/null 2>&1 || {
        fail "npm ${expected_npm} is required"
    }

    actual_node="$(node --version 2>/dev/null || true)"
    [[ "${actual_node}" == "${expected_node}" ]] || {
        fail "Node.js ${expected_node#v} is required; found ${actual_node:-unavailable}"
    }
    actual_npm="$(npm --version 2>/dev/null || true)"
    [[ "${actual_npm}" == "${expected_npm}" ]] || {
        fail "npm ${expected_npm} is required; found ${actual_npm:-unavailable}"
    }
}

[[ "$#" -eq 1 ]] || {
    usage >&2
    exit 1
}

case "$1" in
    --help|-h)
        usage
        ;;
    preflight)
        check_toolchain
        printf 'Operator console toolchain ready: %s, npm %s.\n' \
            "${expected_node}" "${expected_npm}"
        ;;
    bootstrap)
        check_toolchain
        cd "${project_root}"
        npm ci --ignore-scripts
        ;;
    validate)
        check_toolchain
        [[ -x "${python_bin}" ]] || {
            fail "Python 3.14 environment not found; run ./setup.sh first"
        }
        cd "${project_root}"
        npm ci --ignore-scripts
        npm run check:protocol
        npm run lint
        npm run typecheck
        npm run test
        npm run build
        "${python_bin}" -m operator_api.static_assets \
            --verify "${project_root}/dist/operator-console"
        ;;
    verify)
        check_toolchain
        [[ -x "${python_bin}" ]] || {
            fail "Python 3.14 environment not found; run ./setup.sh first"
        }
        cd "${project_root}"
        "${python_bin}" -m operator_api.static_assets \
            --verify "${project_root}/dist/operator-console"
        ;;
    *)
        usage >&2
        exit 1
        ;;
esac
