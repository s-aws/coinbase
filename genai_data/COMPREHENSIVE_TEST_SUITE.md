# Comprehensive Test Suite

Reconciled with the `prod` checkout on 2026-12-02. Current source and tests
remain the evidence for runtime behavior.

## Overview

This repository maintains a layered pytest suite with one complete local
non-external validation gate. The suite is designed to protect
concurrency safety, ID discipline, and stealth/follow-up lifecycle behavior
with a simple, repeatable execution policy.

## Current Inventory (2026-12-03)

- `tests/unit/`: 46 test files
- `tests/integration/`: 7 test files
- `tests/regression/`: 90 test files
- `tests/e2e/`: 2 test files
- `tests/external/`: 1 test file
- `tests/` root: 2 test files

Exact source inventory: `tests/TEST_FILES_INDEX.md`. These are file counts,
not collected cases or measured coverage.

## Directory Map

- `tests/unit/`
- `tests/integration/`
- `tests/regression/`
- `tests/e2e/`
- `tests/external/`

## Required Execution Policy

For every non-agent-file change, run the complete local non-external suite. It
includes the mandatory regression tests and must exit `0` before handoff:

```bash
./scripts/run_tests.sh
```

Run this suite sequentially. This repository does not provide a
parallel test runner. Do not run focused test files, name filters, or individual
test cases unless the user explicitly requests them.

## Suite Coverage Focus

### Unit coverage highlights
- orderbook v2 behavior and claim ledgers
- fee regime adaptation and profit validation
- size validation and increment quantization
- authoritative fill-ledger reads and exact-fill event projection
- strict typed Hotpoint persistence mapping and malformed evidence rejection
- WebSocket factory freshness, role-specific retry policy, and exception
  translation
- fixed-size public-replica generations, sequence/heartbeat anomalies, and
  monotonic staleness without admission authority
- raw-value public occurrence correlation, pre-queue ticker structure
  admission, unknown-count boundary construction/merge, and queue preservation
- coherent bid/ask spread derivation, including locked, crossed, malformed,
  non-positive, Boolean, and non-finite evidence
- condition evaluators and stealth manager helpers

### Integration coverage highlights
- stealth order workflow and bridge interactions
- anchor repricing integration (phase and regression boundaries)
- engine ID workflow and order processing interactions

### Regression coverage highlights
- versioned exchange-free performance reporting for no-database and isolated-
  database workloads, including repetition floors, production-port refusal,
  exact durable projections, restart recovery, and UUID-scoped cleanup
- flat hierarchy guarantees
- order id/client order id discipline
- durable terminal-decision replay, filled/cancelled namespace independence,
  atomic child rollback, and database-serialized cancellation-cap enforcement
- provisional cumulative-observation audit, monotonic merge, complete REST
  paging, stable convergence, exact ledger idempotency, retry/quarantine, and
  post-commit consumer behavior
- runtime controller STARTING/readiness, sticky startup-pause, pause/resume,
  and drain correctness
- startup admission rejection across dashboard, stealth reveal, and hotpoint
  placement origins
- atomic Hotpoint parent/execution finalization and rollback, strict restart
  hydration, epoch-clock expiry, exchange-ID decay cancellation, and truthful
  non-terminal cancel-response outcomes
- atomic Execution Core admission for all six operator-originated strategy
  commands, including transition-wins, admitted-work-finishes, drain wait, and
  exception-release cases
- projection/hook port composition, established dashboard publisher delegation,
  and default-fill-before-event-stream callback ordering
- instance-owned operator transport isolation, listener bind failure, retained
  thread/task cleanup, active-RPC response-before-close, and post-`STOPPED`
  lifecycle ordering
- operator JSON-RPC framing and method-specific validation, exact method and
  dispatch inventory, closed result contracts for all methods, fail-closed
  malformed/invalid-format producer results, fixed-vocabulary parity,
  discriminated span/cancel states, realistic hydrated projections,
  one-response correlation, post-handler error-before-projection ordering,
  independent projection-failure isolation, method-specific notification
  builders, response-first bootstrap notification gating and catch-up,
  bootstrap-free health reads, browser cutover, and lossless versioned
  backup/import behavior
- pinned frontend entrypoint/toolchain/lockfile enforcement, deterministic
  schema-derived declarations, verified Vite production assets, safe
  same-listener HTTP delivery, WebSocket-upgrade preservation, and console
  health proof; Stage 3 Vitest coverage additionally freezes bootstrap gating,
  request correlation, reconnect without replay, bounded client projections,
  strategy-family/orphan navigation, and execution-identity evidence
- stop-dominant initial fee refresh, coherent sampled dashboard status with
  stop-dominant publication, websocket factory composition, fresh private
  reconnect clients/generations, disconnect ownership, and retryable engine
  cleanup
- stable public replica IDs, per-open baseline reset, passive gap evidence, and
  unchanged ticker admission
- malformed public ticker envelope/event/row survival, configured-product
  allowlisting, valid-sibling ordering, all-product continuity reset,
  unusable-envelope liveness exclusion, and loud downstream failures
- crossed public quote sanitization with valid-sibling continuation, locked-
  quote preservation, count-all/warn-once health, no continuity boundary,
  spread-hold reset, nullable telemetry quotes, and operator-spread omission
- cross-source drift routing and authoritative execution reconciliation
- DB cursor thread-safety guarantees
- DB production-guard behavior for pytest and direct test-shaped scripts
- module-zone direction, import-cycle, broad constructor capability, and
  reflection-debt freeze contracts
- guarded runtime database identity and fresh/existing-state validation,
  complete schema creation, existing row-count preservation, and idempotency
- clean-worktree release validation, foreground deployment composition, and
  stable `PAUSED` dashboard-health proof
- confirmed rearm/Rehide, operator stop/withdrawal, guarded deletion, UI
  visibility, and per-condition threshold offsets

### E2E coverage highlights
- top-level trading workflow traces
- user-message order flow traces

### Unit coverage highlights
- bridge cleanup retry after bounded scheduler joins or stop exceptions

### External coverage highlights
- credential-gated Coinbase REST contract checks; sandbox routing is not
  configured by the current fixture
- optional live websocket smoke (opt-in marker path)

## Command Reference

### Default local validation
```powershell
pytest -c tests/pytest.ini tests -m "not external" -v --tb=short
```

### Focused runs

Focused selections require an explicit user request.

### External opt-in
```powershell
$env:COINBASE_API_KEY = "..."
$env:COINBASE_API_SECRET = "..."
$env:COINBASE_USE_SANDBOX = "true"
pytest tests/external/ -v -m external
```

## Reliability and Safety Features

- strict marker enforcement (`tests/pytest.ini`)
- short traceback mode for fast triage (`--tb=short`)
- test DB safety guard in `tests/conftest.py` to prevent accidental prod DB writes
- direct test-process DB guard in `database/database.py`
- deterministic behavior checks for race-condition fixes

## Adding New Coverage

When adding code:
1. Add unit tests for pure logic.
2. Add integration tests for multi-module flows.
3. Add regression tests for bug classes or invariants that could recur.
4. Update this file if a new test domain or major category is introduced.

## Operational Checklist Before Merge

1. The complete local non-external suite passes.
2. New tests remain simple and cover the changed behavior and failure mode.
3. No focused selection or unexplained flaky retry was used to obtain a pass.
4. External tests run when live/sandbox exchange-facing behavior changed and
   the run was explicitly enabled.

---

Last reconciled with checkout: 2026-11-28
