# Testing Strategy

Reconciled with the `prod` checkout on 2026-12-02. Current source and tests
remain the evidence for runtime behavior.

This project uses pytest with one simple default gate: the complete local
non-external suite. Focused selections are opt-in and may be run only when the
user explicitly requests them.

## Non-Negotiable Gate

For every non-agent-file change, run the complete local non-external suite. It
contains the mandatory regression directory and must exit `0` before handoff:

```bash
./scripts/run_tests.sh
```

Exception (docs/process-only): if changes are limited to agent/context files (`AGENTS.md`, `agent.md`, `ai-context.md`, `genai_data/AGENT_*.md`, `genai_data/agent_state.md`), regression tests may be skipped.

## Milestone Closeout

Run the complete non-external suite sequentially. Tests frequently monkeypatch
process globals and several tests touch shared files or the test database. This
repository does not provide a parallel test runner.

## Current Inventory (2026-12-03)

- `tests/unit/`: 46 test files
- `tests/integration/`: 7 test files
- `tests/regression/`: 90 test files
- `tests/e2e/`: 2 test files
- `tests/external/`: 1 test file
- `tests/` root: 2 test files

Exact source inventory: `tests/TEST_FILES_INDEX.md`. These are file counts,
not collected cases or measured coverage.

## What Each Layer Covers

### Unit
Fast, isolated behavior verification.
Examples:
- orderbook and claim-ledger behavior
- fee/profit/size calculations
- exact fill-ledger reads and event-stream projection
- strict typed Hotpoint persistence mapping and malformed-row rejection
- WebSocket factory freshness, retry ownership, and SDK-close translation
- bounded passive public-replica sequence/heartbeat health
- aggregate public-feed union-liveness, typed exact-versus-unknown continuity
  evidence, concurrent recovery, out-of-order monotonic observations, and
  narrow market-dependent bridge gating during total blindness
- finite public-ticker numeric admission, worker survival, bridge compatibility
  normalization, and last-known-good adaptive-volume preservation
- stealth policy normalization
- bridge cleanup retry after bounded scheduler joins or stop exceptions

### Integration
Cross-module workflows with realistic collaboration boundaries.
Examples:
- stealth workflow integration
- anchor repricing integration
- bridge wiring and engine id workflow

### Regression (release gate)
High-risk bug prevention and invariants.
Examples include:
- ID discipline and flat hierarchy
- durable terminal decision replay, independent filled/cancelled namespaces,
  two-connection cancellation-cap serialization, filled cap bypass, atomic
  rollback, and post-commit hydration recovery
- confirmed revealed rearm, manual Rehide, and move/reprice placement safety
- atomic Hotpoint root/execution-identity rollback, strict empty-versus-error
  startup hydration, epoch-clock expiry, exchange-ID decay cancellation, and
  non-terminal cancel-response classification
- durable operator cancellation, stopped-source follow-up suppression, and
  guarded deletion of unresolved exposure
- composite reveal-threshold offsets and manual-edit invalidation
- runtime controller STARTING/readiness, sticky startup-pause, and
  typed private-feed interlocks, admission/drain behavior, and recovery that
  cannot override a manual pause
- startup orchestration order and originating-action rejection before readiness
- all six Execution Core originating commands under deterministic pause and
  shutdown interleavings, application in-flight drain accounting, exception
  cleanup, and the non-nested Rehide guard
- canonical composition of one shared set of projection/hook adapters,
  dashboard projection delegation, and preserved default-fill/event-stream
  callback order
- instance-isolated operator listener/session/fanout state, fail-fast bind
  errors, bounded response-before-close shutdown, thread/task cleanup, and
  transport stop only after runtime `STOPPED`
- stop races across fee refresh legs, sampled dashboard status publication,
  websocket factory composition, per-attempt client freshness, disconnect
  ownership, closed-connection translation, and retryable engine cleanup
- instance-owned market metrics, timestamp-monotonic history replay, bounded
  telemetry backpressure, fail-soft persistence/retention, lazy market SQL, and
  explicit composition/dashboard reader wiring
- stable public replica IDs, per-open observation generations, fixed-size
  sequence/heartbeat health, and anomaly evidence with unchanged ticker
  admission
- aggregate public-feed blind-interval recovery ordered before the next ticker,
  process-lifetime fresh-client retry, aggregate blindness gating/recovery,
  fail-closed observer defects, and preserved boundaries through both bounded
  queue-recovery paths without fabricating a missing-event count
- authenticated user-channel topology, connection-generation sequence fencing,
  PATCH/UPDATE pagination and live dispatch, fail-closed malformed/overflow
  handling at both queue boundaries, whole-envelope atomic admission, initial
  snapshot/bootstrap timeout, exact reconciliation before LIVE, private-feed
  interlock retention on failure, generation-drain fencing, position isolation,
  keyed per-COID FIFO, and `EXPIRED` cleanup
  (`tests/regression/test_user_channel_patch_dispatch.py`)
- strict operator JSON-RPC framing; complete param/result/notification
  schema inventories; fixed-enum/dispatch parity; representative nonempty
  results for all 20 methods; missing/extra/wrong-type/invalid-format producer
  failures; post-handler error-before-projection ordering and independent
  projection-failure isolation; span/cancel discriminants; one-response
  correlation; response-first bootstrap notification gating, catch-up, failure
  retention, and bootstrap-free health reads; current notification-builder
  conformance; browser cutover; and backup-version contracts
- provisional-observation merge, exact REST paging/convergence, retry,
  quarantine, restart recovery, and terminal consumer barriers; this includes
  terminal external base-sized market success with nullable accepted price and
  suppressed automation, plus fail-closed internal ownership, quote sizing,
  nonterminal status, size/price conflict, and quote-sized fill evidence
- fresh-database enforcement, release validation, foreground paused deployment,
  and authoritative dashboard-health contracts
- source-only modular-monolith enforcement for module classification, allowed
  dependency direction, exact reverse-edge and cycle debt, broad constructor
  capability surfaces, and dependency-obscuring reflection
- source-only retirement of the exact, disjoint Operator Toolbox Safety Stage
  1, Stage 2, Stage 3B, and Stage 3C mutation, import-active, hard-coded incident,
  contract-invalid, broad-dump, redundant, broken, isolation-bypassing,
  superseded-network, misleading-measurement, legacy-generator, and historical
  artifact, and superseded database-probe surfaces;
  schema-validated exact retained-tool inventory, source digests, main guards,
  final reviewed-retained state, mandatory pre-side-effect disclosure, empty
  debt, declared capabilities, sole database-write boundary, reset caller, and
  known mutation/credential-output signatures; fake-cursor lifecycle-audit
  coverage freezes mandatory targeting, disclosure-before-connection,
  canonical exchange mapping, nonrecursive flat-lineage handling, evidence
  classes, allowlisted output, and optional market-context behavior;
  Stage 3D fake-client fee-diagnostic coverage freezes explicit product/order
  targets, disclosure before authenticated-client construction, exactly two
  synchronous schedule reads without a worker, bounded complete fill
  pagination, stable order evidence, Decimal aggregation, identifier
  assertions, allowlisted output, sanitized failures, and fallback rejection;
  Stage 3F additionally freezes the version-2 final contract and candle
  disclosure ordering before client construction, optional-table preparation,
  authenticated reads, and PostgreSQL writes

### E2E
Top-level user-message and workflow tests.

### External
Credential-gated Coinbase contract tests and optional public-feed smoke.

External execution is separately authorized. The current fixture does not
pass its sandbox URL into RESTClient; `COINBASE_USE_SANDBOX=true` is only an
assertion. See `docs/EXTERNAL_TESTING_RUNBOOK.md`.

## Standard Command Set (Linux/Bash)

### Default local validation
```bash
./scripts/run_tests.sh
```

### Cancellation resource stress

```bash
./scripts/run_cancel_stress.sh
```

This Linux-only, exchange-free harness measures the bounded dashboard
cancellation-publication path in a fresh process. It reports CPU time, idle CPU,
resident/traced memory growth, retained asyncio tasks, threads, file
descriptors, publisher count, and retained dashboard state. It complements but
does not replace the complete pytest gate.

```bash
./scripts/run_cancel_pipeline_stress.sh
```

The pipeline harness adds authenticated user-envelope reduction, keyed worker
dispatch, real isolated-test-database writes, terminal external-order cleanup,
and dashboard publication. It refuses port 5432, removes only its generated
UUID rows, verifies that per-order runtime maps are empty at quiescence, and
fails if full-state publication exceeds the configured UI-frame rate or the
default 32 KiB transmitted-byte budget per measured cancellation.

```bash
./scripts/run_user_recovery_stress.sh
```

The recovery harness repeatedly desynchronizes the authenticated feed with a
sequence gap, verifies stale-generation fencing and clean snapshot recovery,
then persists active external orders across engine replacement. A new engine
must reload durable external provenance, hydrate live venue state, process the
terminal cancellations, and release generated parent, order, claim, lock,
dispatcher, and generation-inflight state.

### Attributable performance baselines

```bash
./scripts/run_performance_baseline.sh --profile smoke
./scripts/run_performance_database_baseline.sh --profile smoke
```

The first command is database-free and measures public ticker, keyed dispatch,
fake REST admission, and operator publication. The second starts the isolated
test PostgreSQL instance and measures shared-cursor contention, lifecycle
backlog/delivery, private event-to-durable quiescence, and restart recovery.
Both emit `performance-baseline/v1`; their baseline profile requires at least
five repetitions. The database launcher retains the loopback and port-5432
refusal, never constructs an exchange client, and removes only workload-owned
UUID rows. These commands are evidence harnesses, not substitutes for the
complete suite and not host-independent speed gates.

### Deployment-only performance regression gate

```bash
./scripts/run_performance_gate.sh
```

This is the recurring timing owner, but only during stopped-runtime deployment
preflight. It is intentionally absent from ordinary pytest and
`scripts/validate_release.sh`. The wrapper requires a clean current commit,
forces the isolated test database to loopback port `9876`, unsets Coinbase
credentials and runtime-database variables in its child environment, and runs
the existing no-database and database baseline launchers exactly once each. It
then invokes one evaluator over both `performance-baseline/v1` reports.

`scripts/performance_budgets.json` pins the Python 3.14.8 four-CPU reference
host, exact baseline configurations and workload parameters, three paired
clean evidence sessions, zero exchange calls, zero per-repetition thread/file-
descriptor growth, and fixed p95 ceilings. The ceilings are benchmark
regression budgets for these exact workloads, not production SLOs. Host drift,
contract drift, correctness failure, resource growth, or a timing breach fails
the attempt without automatic retry. Only the fixed files
`latest-no-database.json`, `latest-database.json`, and
`latest-evaluation.json` are retained under ignored
`.local/performance-evidence/gate/`.

### Focused runs

Do not run a single test file, a name-filtered selection, or a single test case
unless the user explicitly asks for focused validation.

### External opt-in runs
```bash
export COINBASE_API_KEY="..."
export COINBASE_API_SECRET="..."
export COINBASE_USE_SANDBOX="true"
./.venv/bin/python3.14 -m pytest tests/external/ -v -m external
```

### External websocket smoke (explicit opt-in)
```bash
export COINBASE_ENABLE_WEBSOCKET_EXTERNAL="true"
./.venv/bin/python3.14 -m pytest tests/external/test_coinbase_api.py -v -m websocket --tb=short
```

## Test Environment Safeguards

`tests/conftest.py` enforces DB safety:
- replaces runtime `COINBASE_DB_*` values with the isolated
  `COINBASE_TEST_DB_*` target (default port `9876`)
- starts `scripts/test_database.sh` unless `COINBASE_TEST_DB_AUTOSTART=0`
- runs the same additive `database.schema` implementation used by guarded
  runtime deployment and destructive reset recreation before test collection
- refuses localhost:5432 connections unless `ALLOW_PROD_DB=1`

`scripts/validate_release.sh` is the automated clean-worktree wrapper around
the canonical locked frontend validation/build, complete Python suite, graph
check, and final Git/diff checks. It performs no live deployment and does not
run the host-sensitive performance gate. `scripts/deploy_runtime.sh` invokes
that gate after release validation and before production-database bootstrap.
The canonical frontend gate also runs strict TypeScript and ESLint checks plus
the complete Vitest suite. Stage 3 client tests freeze bootstrap notification
gating, response correlation, visible malformed/unknown variants, reconnect
without replay, bounded projection state, flat strategy-family navigation,
orphan visibility, and the `client_order_id` versus exchange-evidence boundary.
Stage 4 tests add strict shared policy validation, canonical span-plan contract
coverage, immutable review snapshots, exact-payload partial resume, transport
outcome classification, admission gating, and rendered composer interactions.
Stage 5A tests add strict Cancel/Rehide/reprice-now/move-revealed response and
target-identity validation, sent-mutation unknown-outcome handling, lifecycle
and projection eligibility, immutable intervention reviews, exact move payloads,
manual resend only after a proven not-sent outcome, no retry after an unknown
outcome, and rendered confirmation/paused-gating interactions.
Stage 5B tests add strict export/import and root-maintenance wire-result
validation, exact root identity/value correlation, mutation timeout
classification, `RUNNING`/`PAUSED` maintenance eligibility, immutable independent
reviews, blank-field rejection, exact not-sent resend, no unknown-outcome replay,
version-2 and legacy backup parsing, Hotpoint-loss warnings, file-size and
document-shape rejection, non-atomic per-entry partial evidence, asymmetric
export/import gates, and rendered maintenance/backup interactions.
`tests/regression/test_deployment_automation.py` pins the frontend and
performance-gate entrypoints, pre-bootstrap ordering, excluded destructive/
resume/push behavior, and stable `PAUSED` health contract;
`tests/regression/test_operator_static_assets.py` pins production-build and
same-listener HTTP delivery behavior.

`database/database.py` also refuses test-shaped direct script processes from connecting to localhost `5432` unless `ALLOW_PROD_DB=1`. This covers root-level scripts such as `test_*.py` that do not load `tests/conftest.py`.

Linux setup uses a user-owned PostgreSQL cluster under
`.local/test-postgres`, listening only on `127.0.0.1:9876`. Manage it with:

```bash
./scripts/test_database.sh start
./scripts/test_database.sh status
./scripts/test_database.sh stop
```

This guard exists to prevent accidental writes to production-like local DB instances during tests. It does not make destructive SQL safe; still inspect target host/port before any reset or restore.

## When to Add Tests

- Bug fix: add a regression test that fails pre-fix and passes post-fix.
- New behavior: add unit + integration coverage.
- Message contract change: add/update regression tests for request/response payload behavior.
- Schema or persistence change: add regression coverage around migration/compatibility and lock safety.
- Stealth lifecycle change: add regression coverage for exchange-facing side effects, active placement state, mutation claims, bridge/dashboard wiring, and zero-fill/terminal-state guards.

For the Stage 9.2B/9.2D lifecycle-outbox foundation, unit coverage freezes the
versioned immutable enum-backed envelope, UTC normalization, context
detachment, cursor-owned serialization, absence of a public auto-commit append
path, owned-worker lifecycle, projection-failure isolation, startup storage
probe, and exact requeue. Database regression coverage freezes required
schema, unique identity, no foreign key, ordered lane claims, lease/retry/
quarantine state, atomic idempotent projections and acknowledgement, exact
requeue, and the global pending-evidence cleanup guard. Operator, startup, and
deployment regressions freeze health/recovery schema, startup order, and the
zero-quarantine deployment barrier. Stage 9.2C coverage additionally freezes
atomic canonical-state/outbox rollback, ordered fill-before-terminal batches,
placement-block reason deduplication, pre-REST attempted evidence, accepted and
failed placement finalization, terminal-child creation, cancellation/rearm,
restart `PENDING` reset versus `TRIGGERED` preservation, invalid-price
containment, version-3 event-time projection, and removal of the synchronous
lifecycle producer path.

## Stealth Lifecycle Test Checklist

For cancellation/rearm changes, prove that:
- accepted local intent is distinguished from confirmed exchange closure;
- Rehide/reprice reaches HIDDEN only after exact zero-fill cancellation;
- rejection/timeouts retain placement identity and restart recovery;
- intentional operator stop suppresses new source follow-ups and hotpoints
  while fill accounting and already-created children remain valid;
- unresolved exposure stays visible and protected from deletion;
- bridge/dashboard handlers use the existing canonical lifecycle path.

For ordinary terminal follow-up changes, also prove that:

- the same `(source client_order_id, FollowUpKind)` replays its first decision;
- filled and cancelled kinds for one source do not suppress each other;
- concurrent cancelled sources cannot overrun one root replacement budget;
- child, flat lineage, cancellation count, and decision roll back together;
- external ownership is durable before the no-follow-up decision; and
- an unpublishable committed child releases the process-local claim for retry;
  a publishable decision discards that claim so memory stays bounded.

For Hotpoint persistence or decay changes, also prove that:

- accepted parent and execution identity commit or roll back together;
- post-acceptance local failure consumes the slot and requests pause;
- empty restart history is valid, while failed or malformed history disables
  only Hotpoint work;
- persisted and runtime rate-limit timestamps use the same epoch clock;
- Coinbase cancellation receives the exchange ID, never `client_order_id`;
  and
- cancel response classification does not claim terminal lifecycle truth.

For shared Coinbase REST read-admission changes, also prove that:

- recovery and ordinary reads remain mutually exclusive across worker threads;
- successful zero-budget headers close admission until the reset delay;
- raw header keys and SDK-normalized rate-limit attributes are equivalent;
- missing response-budget headers impose conservative inter-read spacing; and
- HTTP-429 retries remain bounded without extending automatic retry to
  placement or cancellation mutations.

## Pre-Merge Checklist

1. Relevant new/updated tests stay simple and outcome-oriented.
2. The complete local non-external suite passes.
3. External tests run only with explicit opt-in and safe credentials/routing.
4. No focused selection or flaky retry was used to obtain a pass.

## Debugging Failed Tests

1. Use the complete-suite traceback to verify fixture assumptions and
   enum/string contracts.
2. Check whether failure is deterministic or race-related without narrowing
   the test selection unless the user approves a focused run.
3. For race failures, inspect lock scope and claim/release paths before changing
   business logic.
4. Use `genai_tools/` scripts for DB/event trace inspection when needed.

---

Last reconciled with checkout: 2026-12-03
