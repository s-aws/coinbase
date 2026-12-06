#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python_bin="${VENV_DIR:-${project_root}/.venv}/bin/python3.14"

usage() {
    cat <<'EOF'
Usage:
  ./scripts/bootstrap_runtime_database.sh

Required environment variables:
  COINBASE_DB_HOST
  COINBASE_DB_PORT
  COINBASE_DB_NAME
  COINBASE_DB_USER
  COINBASE_DB_PASSWORD

Optional environment variable:
  DEPLOYMENT_DATABASE_MODE=fresh|existing  (default: fresh)

The script verifies the environment-selected database identity and selected
trading-state contract, applies the canonical additive schema bootstrap, and
verifies every required runtime table. Existing mode requires a complete,
populated canonical runtime schema and proves required-table row counts are
unchanged by bootstrap. Existing market-candle/tick telemetry is allowed. It
does not start the trading engine.
EOF
}

fail() {
    printf 'runtime database bootstrap: %s\n' "$*" >&2
    exit 1
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    usage
    exit 0
fi

[[ "$#" -eq 0 ]] || {
    usage >&2
    fail "this command does not accept arguments; configure COINBASE_DB_* explicitly"
}

cd "${project_root}"

required_variables=(
    COINBASE_DB_HOST
    COINBASE_DB_PORT
    COINBASE_DB_NAME
    COINBASE_DB_USER
    COINBASE_DB_PASSWORD
)
for variable_name in "${required_variables[@]}"; do
    [[ -n "${!variable_name:-}" ]] || {
        fail "${variable_name} must be set explicitly and cannot be empty"
    }
done

[[ "${COINBASE_DB_PORT}" =~ ^[0-9]+$ ]] || {
    fail "COINBASE_DB_PORT must be an integer"
}
db_port_decimal=$((10#${COINBASE_DB_PORT}))
((db_port_decimal >= 1 && db_port_decimal <= 65535)) || {
    fail "COINBASE_DB_PORT must be between 1 and 65535"
}

[[ -x "${python_bin}" ]] || {
    fail "Python 3.14 environment not found; run ./setup.sh first"
}
"${python_bin}" -c \
    'import sys; raise SystemExit(sys.version_info[:2] != (3, 14))' || {
    fail "${python_bin} must use Python 3.14"
}

database_mode="${DEPLOYMENT_DATABASE_MODE:-fresh}"
case "${database_mode}" in
    fresh|existing) ;;
    *)
        fail "DEPLOYMENT_DATABASE_MODE must be exactly fresh or existing"
        ;;
esac
export DEPLOYMENT_DATABASE_MODE="${database_mode}"

configured_target="${COINBASE_DB_HOST}:${COINBASE_DB_PORT}/${COINBASE_DB_NAME}"
printf 'Configured runtime database: %s (user=%s, mode=%s)\n' \
    "${configured_target}" "${COINBASE_DB_USER}" "${database_mode}"
printf 'Verifying connected identity and %s trading-state contract...\n' \
    "${database_mode}"

"${python_bin}" - <<'PY'
import os

from database.database import PostgresDB
from database.schema import (
    REQUIRED_TABLES,
    initialize_database_schema,
    verify_database_schema,
    verify_existing_runtime_database,
    verify_fresh_runtime_database,
)

db = PostgresDB()
try:
    rows = db.execute_query(
        """
        SELECT current_database() AS database,
               current_user AS database_user,
               inet_server_addr()::text AS server_address,
               inet_server_port() AS server_port
        """
    )
    if len(rows) != 1:
        raise RuntimeError("database identity query did not return exactly one row")
    identity = rows[0]
    expected_database = os.environ["COINBASE_DB_NAME"]
    expected_user = os.environ["COINBASE_DB_USER"]
    if identity["database"] != expected_database:
        raise RuntimeError(
            "connected database mismatch: "
            f"expected {expected_database!r}, got {identity['database']!r}"
        )
    if identity["database_user"] != expected_user:
        raise RuntimeError(
            "connected database user mismatch: "
            f"expected {expected_user!r}, got {identity['database_user']!r}"
        )
    server_address = identity["server_address"] or "local-socket"
    print(
        "Connected database identity: "
        f"database={identity['database']} "
        f"user={identity['database_user']} "
        f"server={server_address}:{identity['server_port']}"
    )
    database_mode = os.environ["DEPLOYMENT_DATABASE_MODE"]
    if database_mode == "fresh":
        before_counts = verify_fresh_runtime_database(db)
        print(
            "Fresh trading-state check: "
            f"{len(before_counts)} existing runtime table(s), "
            "0 trading rows; market telemetry tables permitted"
        )
    else:
        before_counts = verify_existing_runtime_database(db)
        print(
            "Existing trading-state check: "
            f"{len(before_counts)} required table(s), "
            f"{sum(before_counts.values())} total row(s); "
            "market telemetry tables permitted"
        )

    print("Applying canonical additive runtime schema...")
    initialize_database_schema()
    verify_database_schema(db)

    if database_mode == "fresh":
        after_counts = verify_fresh_runtime_database(db)
        print(
            "Fresh post-bootstrap check: "
            f"{len(after_counts)} required table(s), 0 trading rows"
        )
    else:
        after_counts = verify_existing_runtime_database(db)
        if after_counts != before_counts:
            changed_counts = ", ".join(
                f"{table_name}={before_counts[table_name]}"
                f"->{after_counts[table_name]}"
                for table_name in REQUIRED_TABLES
                if before_counts[table_name] != after_counts[table_name]
            )
            raise RuntimeError(
                "Existing runtime database row counts changed during "
                f"schema bootstrap: {changed_counts}"
            )
        print(
            "Existing trading-state preservation check: "
            f"{len(after_counts)} required table(s), "
            f"{sum(after_counts.values())} total row(s) unchanged"
        )
    print(
        "Database schema is ready "
        f"({len(REQUIRED_TABLES)} required tables verified)."
    )
finally:
    db.disconnect()
PY

printf 'Runtime database schema bootstrap complete for %s.\n' \
    "${configured_target}"
