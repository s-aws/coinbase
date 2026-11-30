# Reconciliation Boundary

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Stage 8.1 approved 2026-11-29 |
| Checklist or objective | Modular-monolith boundary checklist item 8, Stage 8.1 |
| Last evidence review | 2026-11-29, `prod` Stage 8.1 closeout |
| Implementation | Stage 8.1 implemented and validated; Stage 8.2 not approved |

## Problem

Before Stage 8.1, the read-only startup and periodic open-order drift auditor's
local-status helper constructed and disconnected `PostgresDB` inside the
reconciliation module. That hid persistence construction outside `main.py`,
created the last forbidden reconciliation-to-persistence import, and prevented
the reader capability from being reviewed independently of the audit policy.

The original item-8 wording also covered historical audit repair. That larger
runtime problem no longer exists: authoritative execution reconciliation
replaced synthetic progress, direct auto-heal, and missed-fill repair. Current
drift repair is explicitly commanded through `OrderEngine` and durable exact
execution state. Unsupported historical diagnostics remain a separately gated
Stage 8.2 cleanup decision.

## Evidence From the Current Checkout

- `core/startup_reconciler.py` declares and validates the narrow
  `ReconciliationOrderStatusReader`; it contains no database import or SQL.
- `database.order.list_reconciliation_order_statuses` owns the canonical
  two-column query, the persistence adapter delegates through its explicit
  client, and `main.py` supplies that same adapter to startup and periodic
  reconciliation.
- `core.periodic_reconciler.py` reuses the injected reader and emits a
  `ReconciliationReport` to its composition callback. `module_boundaries.toml`
  retains an empty item-8 reverse-import sentinel.
- `main.py` routes startup work through
  `OrderEngine.reconcile_authoritative_execution_startup` and periodic owned
  contradictions through `OrderEngine.request_authoritative_execution` with an
  `ExecutionReconciliationReason`.
- `business/execution_reconciliation.py` already consumes injected REST and
  persistence capabilities. It owns exact fill/status convergence, retry,
  quarantine, and post-commit effects.
- `bridges/stealth_order_bridge.py` already obtains persisted active identities
  through its manager-owned injected persistence path.

## Decision

Stage 8.1 introduces one consumer-owned
`ReconciliationOrderStatusReader`. The canonical database helper returns only
the complete `client_order_id` to status mapping through an explicit database
client. The existing `DatabaseOrderPersistenceAdapter` delegates that method,
and `main.py` supplies the same composed adapter to startup and periodic drift
audits.

The auditor remains a query boundary. It emits classification only and has no
writer, repair, exchange-mutation, or generic database capability. Existing
exact-execution methods remain the only repair commands.

## Ownership and Invariants

- `client_order_id` is the sole internal comparison and repair key. Exchange
  `order_id` is not introduced into the open-set report.
- The reconciliation module owns exchange/local classification, not database
  construction, SQL, status mutation, or exact execution.
- `database.order` owns the canonical local-status query. Its adapter adds no
  SQL or transaction scope.
- `main.py` owns construction and supplies the same reader to both audit
  cadences.
- The shared `PostgresDB` cursor lock serializes the two-column read with other
  operations on that connection. Reconciliation acquires no execution or
  strategy lock around the database call.
- Unknown exchange orders remain report-only. Owned contradictions route only
  to durable authoritative execution reconciliation.

## Public Contract

`ReconciliationOrderStatusReader.list_reconciliation_order_statuses()` returns
one complete mapping from non-empty `client_order_id` to non-empty normalized
status. The reader has no mutation method.

`run_startup_reconciliation` requires both a `ReconciliationRestClient` and a
`ReconciliationOrderStatusReader`. Its existing return remains either a
`ReconciliationReport` or `None` when authoritative evidence is unavailable.

## Failure and Transaction Semantics

- The local read is one read-only PostgreSQL statement and adds no transaction
  spanning REST and database evidence.
- Missing, malformed, duplicate-after-normalization, or failed local evidence
  raises at the reader boundary. `run_startup_reconciliation` converts that to
  unavailable evidence.
- Unavailable startup evidence blocks strategy activation and engine readiness.
  A periodic failure is logged and retried on the next cadence.
- REST pagination, drift classification, `fail_on_drift`, exact-work
  persistence, retry, quarantine, and terminal-effect semantics do not change.

## Scope

- Inject the local status reader into startup and periodic reconciliation.
- Add the canonical narrow query and adapter delegation.
- Compose the capability in `main.py` using the existing explicit database
  client.
- Retire item-8 import debt and retain its empty regression sentinel.
- Replace direct-SQL reconciliation tests with reader, composition, failure,
  and no-mutation boundary coverage.
- Reconcile living documentation, checklist state, and repository graph.

## Non-Goals

- Restoring auto-heal, synthetic fill progress, historical-fill backfill, or
  direct status repair.
- Changing authoritative exact execution or stealth rearm recovery.
- Adding a historical query API, operator repair method, UI, CLI, or transport.
- Changing schema, data, exchange calls, cadence, deployment, bootstrap, or
  reset behavior.
- Deleting or redesigning historical audit utilities; that is Stage 8.2 and is
  not approved.
- Durable stealth lifecycle audit delivery; that remains checklist item 9.

## Alternatives Rejected

- Reusing broad `get_parent_orders()` would expose every row column when the
  auditor needs only identity and status.
- Constructing a dedicated `PostgresDB` inside the adapter would retain hidden
  resource ownership and require another connection lifecycle.
- Passing persistence through `OrderEngine` reach-through would couple the
  auditor to an execution owner and obscure its capability.
- Moving modules or introducing a generic reconciliation repository would add
  churn without improving authority.
- Keeping malformed rows as silent omissions can misclassify an owned order as
  unknown-to-local and suppress required exact reconciliation.

## Staged Plan and Blast Radius

### Stage 8.1 - Injected order-status reader

Runtime owners: startup reconciler, periodic reconciler, database order helper,
existing persistence adapter, and composition root. Tests cover reader
delegation, malformed evidence, startup blocking, periodic reuse, explicit
repair routing, no reconciliation SQL/import, and the empty debt sentinel.

There is no schema/data, protocol, UI, CLI, deployment, bootstrap, reset, or
exchange behavior change. The only concurrency change is reuse of the existing
serialized database connection for one startup read and one read per periodic
cadence.

### Stage 8.2 - Historical audit surface closeout

Not approved. Review and decide removal or redesign of stale operator-looking
audit utilities, then close checklist item 8. Stage 8.1 must not modify them.

## Acceptance Criteria

- Neither reconciliation module imports database code or contains SQL.
- Startup and periodic passes receive the same composed narrow reader.
- Malformed or failed local evidence cannot produce an authoritative report.
- Report classification and explicit exact-execution routing remain unchanged.
- Item-8 reverse-import debt is empty and frozen.
- The complete local non-external suite, diff checks, and repository-graph
  build/check pass.
- Stage 8.1 ends in one tracked commit with a clean worktree and no push.

## Open Decisions

None for Stage 8.1. Stage 8.2 requires separate implementation approval.

## Implementation Mapping

- `core/startup_reconciler.py` owns the consumer protocol, validates the
  injected snapshot, and converts unavailable evidence into no report.
- `core/periodic_reconciler.py` requires and reuses the same reader on every
  cadence.
- `database/order.py` owns the canonical two-column query and fail-closed row
  validation; `database/execution_persistence.py` delegates it through the
  adapter's explicit shared client.
- `main.py` composes that adapter once and supplies it to startup and periodic
  reconciliation without exposing a generic database capability.
- `module_boundaries.toml` retains an empty item-8 debt sentinel, and
  `tests/regression/test_reconciliation_boundary.py` freezes the capability,
  delegation, malformed-evidence, no-reach-through, and sentinel contracts.
- The complete local non-external gate passes 1,960 tests with 17 skipped and
  11 external tests deselected. Repository graph build/check reports 444 files,
  9,104 symbols, 1,591 indexed tests, and 207 semantic records.
