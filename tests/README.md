# Test Suite

Reconciled with the checkout on 2026-12-02. The required gate for every
non-agent-file change is the complete local non-external suite, including
regression tests. Run it from the repository root on Linux:

```bash
./setup.sh
./scripts/run_tests.sh
```

For a committed clean worktree, `./scripts/validate_release.sh` first performs
the canonical locked operator-console validation/build, then wraps that same
Python suite with repository-graph, diff, and final cleanliness checks. It does
not run external tests or deploy the runtime.

`AGENTS.md` and `agent.md` control the execution policy. Focused test files,
name filters, and single cases require an explicit user request. Run the suite
sequentially; tests share process globals, files, and a test database.

## Environment

The runtime requires Python 3.14. Setup/release/frontend validation additionally
requires the exact `.node-version` Node.js release and the exact npm version in
`package.json`; on Linux the official Node binary also requires the platform's
`libatomic` package. `tests/pytest.ini` enables strict config and markers,
reports warnings, and treats unhandled thread exceptions as errors.
`pytest-timeout` supplies the configured 30-second per-test timeout.

The frontend gate is one canonical command:

```bash
./scripts/operator_console.sh validate
```

It performs a locked clean install, deterministic generated-declaration check,
lint, strict typecheck, unit tests, production build, and asset verification.
Do not substitute the Vite development server for this gate.

`tests/conftest.py` supplies common mock/sample fixtures and forces PostgreSQL
to the isolated `127.0.0.1:9876/postgres` target, with `postgres` user/password.
Some tests use mocks; others connect to this real test PostgreSQL instance.
There is no SQLite test backend. On Linux, `scripts/test_database.sh` creates a
user-owned cluster under `.local/test-postgres`; pytest starts it on demand and
non-destructively initializes the complete schema before collection. Container
names are operator-managed, not a code requirement.

The test guard rejects localhost port 5432 unless `ALLOW_PROD_DB=1`; leave that
override unset. Runtime `COINBASE_DB_*` variables are deliberately ignored by
pytest. Override an isolated test target only with `COINBASE_TEST_DB_*`.
Set `COINBASE_TEST_DB_AUTOSTART=0` only when another process manages that test
server.

Five exchange-free Linux resource checks are available outside the required
gate: `./scripts/run_performance_baseline.sh --profile smoke` exercises the
attributable public-ticker, keyed-dispatch, fake REST-admission, and operator-
publication workloads; `./scripts/run_performance_database_baseline.sh
--profile smoke` exercises shared-cursor, lifecycle-delivery, private durable-
quiescence, and restart-recovery workloads on isolated PostgreSQL;
`./scripts/run_cancel_stress.sh` exercises dashboard publication alone;
`./scripts/run_cancel_pipeline_stress.sh` traverses authenticated user-event
reduction, the engine worker pool, the isolated database, and the dashboard;
`./scripts/run_user_recovery_stress.sh` exercises private-feed generation
fencing and database-backed process restart recovery.

The Stage 10.2A baseline is intentionally database-free and exchange-free:

```bash
./scripts/run_performance_baseline.sh --profile smoke
./scripts/run_performance_baseline.sh \
    --profile baseline \
    --output /tmp/coinbase-performance-baseline.json
```

The baseline profile requires at least five repetitions. It writes the
versioned `performance-baseline/v1` JSON contract to stdout and, when requested,
atomically to `--output`. Reports contain p50/p95/p99 timing distributions,
throughput, Linux process-resource deltas, correctness assertions, and host/Git
metadata. Fixture setup and warm-up occur before the wall/CPU/throughput window;
teardown follows that window before net resource-growth accounting. The initial
harness has no host-sensitive speed threshold and is not part of the recurring
test gate; compare measurements only between equivalent workloads and inspect
correctness before ranking bottlenecks.

The separately approved Stage 10.2B baseline uses the same report schema and
repetition floor while deliberately mutating only the loopback test database:

```bash
./scripts/run_performance_database_baseline.sh --profile smoke
./scripts/run_performance_database_baseline.sh \
    --profile baseline \
    --output /tmp/coinbase-performance-database-baseline.json
```

Its launcher starts the existing isolated database and inherits the production-
port refusal and exchange-free guards. Setup, schema initialization, warm-up,
and exact UUID cleanup stay outside the measured interval. A run is invalid if
durable row counts differ, lifecycle projections are incomplete, queues or
runtime claims remain, recovery fails to converge, or cleanup leaves generated
rows. The resulting host snapshot is not an SLO or optimization decision.

## Inventory

| Directory | Test files | Purpose |
| --- | ---: | --- |
| `unit/` | 46 | Component logic, concurrency primitives, graph contracts |
| `integration/` | 7 | Cross-module workflows and bridge wiring |
| `regression/` | 90 | Lifecycle, persistence, deployment, architecture, UI, ID, performance, and race boundaries |
| `e2e/` | 2 | In-process trading/user-message workflows |
| `external/` | 1 | Opt-in Coinbase contracts and network smoke |
| `tests/` root | 2 | Exception and lot-tracking integration checks |

See [TEST_FILES_INDEX.md](TEST_FILES_INDEX.md) for the exact file inventory and
[TEST_COVERAGE_SUMMARY.md](TEST_COVERAGE_SUMMARY.md) for domain navigation.
File counts are not collected case counts or measured coverage percentages.
Root repository `test_*.py` diagnostics outside `tests/` are not part of this gate.

## External tests

External tests are deselected by the default command, including static contracts
located in that directory. Credentials and opt-in assertions do not prove
sandbox routing: the fixture records a sandbox URL but does not pass it to
`RESTClient`. The live WebSocket smoke uses a production public feed. External
execution requires separately authorized routing and account scope; see
[the external runbook](../docs/EXTERNAL_TESTING_RUNBOOK.md).

## Adding coverage

Use the existing domain file where possible. Test the observed failure and
outcome, including lock/claim ownership, ID lineage, persistence failure, and
exchange acknowledgement when they apply. Do not infer production coverage
from a static call edge, a passing mock, or a historical completion note.

Fixtures in `api_reference/` and `websocket_reference/` are stored examples;
check their shape against the behavior under test before reusing them.
