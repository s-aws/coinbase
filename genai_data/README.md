# GenAI Data Directory

## Purpose

`genai_data/` is the versioned documentation and agent-context set for this
repository. Versioning makes context changes reviewable and ensures normal Git
reverts restore them together with code.

This repo evolves quickly. Use these files for intended design and navigation,
then verify behavioral claims against the current code, schema, configuration,
and tests.

The living references were reconciled with the `prod` checkout on 2026-12-02.
The checkout retains current references only.

## Read Order

Follow root `AGENTS.md` and `ai-context.md`: read this overview, ID rules,
and current handoff first, then load only task-relevant living references.
The living reference set is:

- `ARCHITECTURE.md`, `MODULES.md`, `MODULE_DEPENDENCIES.md`, `DATA_MODELS.md`
- `CONFIGURATION.md`, `API_REFERENCE.md`
- `ORDER_ID_HANDLING.md`, `ENUM_USAGE_GUIDE.md`, `EXCEPTIONS.md`
- `PARTIAL_FILLS.md`, `MOVE_MECHANISM.md`, `PROFIT_TRACKING_SYSTEM.md`
- `DEBUGGING_STRATEGY.md`, `TESTING_STRATEGY.md`, `COMPREHENSIVE_TEST_SUITE.md`

Current design work is routed separately through
`design_specs/README.md`. Never bulk-load that directory: read only the spec
named for the active task. A design spec describes intended change and cannot
establish current runtime behavior.

Agent process files:
- `AGENT_CHANGE_WORKFLOW.md`
- `AGENT_CONSISTENCY_PROTOCOL.md`
- `agent_state.md`
- `AGENT_HANDOFF_TEMPLATE.md`

## System Snapshot

This is a multithreaded Coinbase trading engine with:
- Instance-owned authenticated feed sequencing and bounded keyed dispatch
  (`core/user_feed_processor.py`).
- Parent/child order lifecycle management under a strict flat hierarchy.
- Restart-idempotent filled/cancelled follow-up decisions with atomic managed
  child, lineage, and cancellation-budget persistence.
- Stealth orders with condition-based reveal, anchor repricing/rearm, manual Rehide, intentional Cancel, and move-revealed flows.
- Durable pre-REST stealth placement-attempt recovery plus atomic canonical
  stealth-state/lifecycle production into a non-cascading leased outbox, with
  retry, quarantine, exact requeue, and operator health. The former
  synchronous lifecycle registry and independent legacy writers are retired.
- Runtime lifecycle control (`STARTING`, `RUNNING`, transitional `PAUSING`, `PAUSED`, `DRAINING`, `STOPPED`) via `core/runtime_controller.py`.
- Startup and periodic exchange/local drift reconciliation
  (`core/startup_reconciler.py`, `core/periodic_reconciler.py`).
- Durable provisional observation audit plus authoritative REST execution
  convergence (`business/execution_reconciliation.py`,
  `business/fill_ledger.py`); exact fills are keyed by Coinbase `entry_id`, and
  terminal effects wait for two stable complete passes.
- Optional Hotpoint origination with atomic accepted root/execution identity,
  strict restart hydration, epoch-based placement caps, and exchange-ID-only
  decay cancellation.
- Versioned dashboard JSON-RPC adapter (`dashboard_server.py` and
  `operator_api/`) over the typed Execution Core, with complete method
  param/result and notification schemas plus method-correlated producer
  validation, a response-first bootstrap notification barrier, one current
  TypeScript consumer, and no parallel browser implementation. The unified
  TypeScript/Vite console has a
  pinned, locked, deterministic build and is served as verified production
  assets from the same operator listener. It provides authoritative monitoring,
  reviewed creation/intervention/maintenance/portability/recovery/cleanup, and
  one conservative unresolved-exposure classification. The two standalone HTML
  prototypes and their exclusive regression surfaces were retired in Stage 6B.
- Instance-owned finite-only market metrics, bounded best-effort `market_tick`
  persistence with unconstrained numeric prices, additive public-source and
  exact-execution identities, target-aware warm replay, and isolated legacy
  migration; field-level finite public-ticker admission before
  strategy/presentation; bounded 250 ms redundant-public-event correlation;
  and passive fixed-size public-replica generation/sequence/heartbeat health,
  with
  authenticated `market_candle_1m` candle backfill retained for future
  analysis. The candle table currently has no runtime reader. Correlation
  health and public counter observations have no strategy authority.
- Cross-venue support libraries remain under `market_intel/` and `external/`,
  but currently have no supported operator entrypoint.

## Stealth Orders in One Paragraph

A stealth order is a local execution plan, not a normal exchange order. It may stay off-exchange until its reveal condition, profitability gate, sizing strategy, and pricing policy allow a placement. Once revealed, the live Coinbase placement is tracked separately from the logical `stealth_order_id`, which allows audited move/reprice/cancel-reentry behavior while preserving the original stealth identity. Confirmed zero-fill rearm returns the same order to hidden evaluation. Intentional Cancel instead stops new triggers and follow-ups while retaining unresolved exposure until confirmation. New-child price retreat is a RepricingPolicy helper; same-side hidden-order retreat and distance-based cancel/re-entry are absent here.

## Non-Negotiable Invariants

- Internal tracking uses `client_order_id`; `order_id` is exchange-facing only.
- Hotpoint decay retains both identities but sends only the accepted exchange
  `order_id` to Coinbase.
- Child orders always link to the original parent (flat hierarchy).
- Terminal follow-up identity is `(source placement client_order_id,
  FollowUpKind)`; process-local claims are not durable completion evidence.
- Children are independent execution units, not independent strategy
  definitions; editable strategy authority remains at the flat-chain root.
- Stealth local state must match live exchange reality: hidden/pending/triggered orders have no active Coinbase placement; revealed orders may have one until cancellation, fill, move/reprice, or reconciliation accounts for it. Intentional local CANCELLED is an automation stop and may retain pending exchange exposure.
- Use enums from `core/enums.py`, not ad hoc strings.
- Respect thread-safety boundaries and existing lock ownership.
- Follow the validation gate in root `AGENTS.md`.

## Main Runtime Entry Points

- `main.py` - sole process composition root; loads settings and explicitly
  wires the REST adapter, credential-configured WebSocket client factory,
  shared orderbook, dashboard transport, stealth
  bridge/manager, Execution Core facade, order engine, runtime controller,
  hook registries, execution projection sink, and reconcilers.
- `scripts/validate_release.sh` - clean-worktree full-suite, graph, and diff
  gate, including the canonical locked frontend validation/build, with no
  live/runtime mutation.
- `scripts/run_performance_baseline.sh` and
  `scripts/run_performance_database_baseline.sh` - exchange-free Stage 10
  evidence entry points for the no-database and isolated-test-database
  attributable workloads. Their baseline profiles require at least five
  repetitions and produce `performance-baseline/v1`; neither standalone
  launcher is an SLO or an ordinary recurring test gate.
- `scripts/run_performance_gate.sh` - deploy-only clean-commit reference-host
  gate that runs both existing baseline launchers once, evaluates the exact
  versioned correctness/resource/p95 contracts in
  `scripts/performance_budgets.json`, and retains one bounded latest evidence
  set under ignored `.local/` state. It is absent from ordinary pytest and
  release validation and runs before runtime-database bootstrap.
- `scripts/bootstrap_node_toolchain.sh` - setup-owned, checksum-pinned Linux
  Node/npm provisioning into the ignored project-local toolchain, with a
  verified user-owned `libatomic` fallback for minimal Rocky hosts.
- `scripts/operator_console.sh` - exact Node/npm preflight with project-local
  toolchain discovery, locked bootstrap, deterministic schema declaration
  generation, frontend validation/build, and production-asset verification
  used by setup, release, and deployment.
- `scripts/deploy_runtime.sh` - foreground deployment owner that validates the
  release, runs the exact reference-host performance gate, bootstraps an
  explicitly selected fresh or populated-existing trading database, launches
  `main` paused, and proves dashboard health before waiting on the engine.
- `scripts/bootstrap_runtime_database.sh` - guarded operator entry point for
  runtime identity plus fresh/existing-state validation and database-only
  schema deployment before `main.py`; market telemetry may remain and existing
  mode proves required-table row counts are unchanged.
- `database/schema.py` - canonical additive runtime-schema implementation and
  shared schema-ownership inspection, fresh/existing-state verification, and
  required-table verification used by deployment, test provisioning, and
  destructive reset recreation.
- `dashboard_server.py` - embedded WebSocket state hub and operator command
  transport. `main.py` explicitly constructs the instance from `ExecutionCore`,
  the operator projection, verified static-assets adapter, listener settings,
  and publication timing, and is the sole owner of its start/stop lifecycle.
  Ordinary HTTP and WebSocket upgrades share the listener. It is not a
  standalone process entrypoint.
- `core/execution_core.py` - transport-neutral query, lifecycle-control,
  originating, strategy-maintenance, and wind-down command boundary.
- `core/order_engine.py` - event ingestion, order lifecycle, follow-up logic.
- `core/execution_ports.py` - narrow persistence, projection, hook, and
  WebSocket client/factory capabilities injected by `main.py`, plus explicit
  hook/projection no-ops for deliberately isolated use.
- `core/execution_core.py` - transport-neutral application shell. Its current
  stages expose typed runtime status/pause/resume, detached active stealth
  queries, and six atomic originating strategy commands used by the dashboard.
- `core/user_feed_processor.py` - private-feed generations, reduction,
  backpressure, per-order FIFO dispatch, and runtime metrics.
- `core/stealth_order_manager.py` - stealth lifecycle and reveal/reprice/move logic.
- `bridges/stealth_order_bridge.py` - evaluation and DB reconciliation loops.

## UI and Ops Entry Points

- Unified browser console: `operator_console/`, served at the operator listener
  root. It is the sole supported browser operator client and provides
  authoritative runtime/strategy/exposure/repricing/fee
  monitoring plus reviewed creation, interventions, maintenance, portability,
  recovery, and guarded cleanup. Browser-local prototype history and
  speculative calculators were intentionally retired rather than promoted to
  execution authority. See `design_specs/OPERATOR_CONSOLE.md`.
- Hotpoint replication is configured per strategy/span and defaults off; no
  global Hotpoint control surface is supported.
- Risk utility script: `__dangerous_delete_all_tables__.py` (destructive manual
  reset only). Its recreation phase delegates to `database/schema.py`; it does
  preserve the bounded, scope-disclosing, best-effort Coinbase candle backfill
  afterward. Incomplete optional history is reported but does not replace
  successful required-schema recreation.

## Quick Troubleshooting Pointers

- Order ownership or linkage confusion: see `ORDER_ID_HANDLING.md`.
- Runtime pause/drain behavior: see `ARCHITECTURE.md` and the versioned runtime
  methods in `API_REFERENCE.md`.
- Execution retries, quarantine, or missing fills: see `ARCHITECTURE.md`
  reconciliation section and `DEBUGGING_STRATEGY.md`.
- Operator request/response mismatch: see `API_REFERENCE.md` JSON-RPC method,
  result-validation, error, and notification contracts plus
  `operator_api/schema.json`.
- Stealth behavior summary: see `ARCHITECTURE.md`, `DATA_MODELS.md`, and `API_REFERENCE.md`.
- Test triage and required commands: see `TESTING_STRATEGY.md`.
- Module ownership, allowed dependency direction, and frozen architectural
  debt: see `MODULE_DEPENDENCIES.md`.

## Documentation Scope

The living references above describe this checkout. Current design specs may
describe proposed or partially implemented work when their status and authority
are explicit. A `DRAFT` authorizes no implementation; an `ACCEPTED` spec records
operator-approved intent but still does not prove current behavior. Remove
rejected or superseded specs, superseded notes, completed handoffs, and incident
reports from the active tree rather than retaining a second archive; Git history
preserves them. `genai_tools/` remains an opt-in toolbox, never implementation
authority.

API fixtures in `api_reference/` and `websocket_reference/` are stored samples,
not a guarantee of current Coinbase behavior. The code graph is checked and
rebuilt using `codex_repo_graph/ENTRYPOINT.md`.

---

Last reconciled with checkout: 2026-12-01
