# Design Spec: Durable Terminal Follow-Up Origination

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Accepted 2026-11-28 |
| Checklist or objective | Execution Core durability checkpoint before stage 5.4C.4 |
| Last evidence review | 2026-11-28, implementation based on `5292e88` |
| Implementation | Code, regression coverage, living documentation, and repository-graph evidence implemented and validated |

> Current behavior is established by the implementation and tests linked below.
> This spec records why those boundaries exist and does not authorize the
> deferred factual-progress, hotpoint, outbox, or partial-fill work.

## Problem

Ordinary `FILLED` and `CANCELLED` follow-up origination previously relied on a
process-local claim plus a randomly generated child `client_order_id`. That
prevented duplicate work inside one process but could not prove completion
after a crash. A restart, recovered terminal event, or repeated authenticated
event could therefore originate another child for the same source placement.

The removed exact-economic-value child lookup was not a valid recovery key.
Different legitimate moves can have the same price and size, while equivalent
duplicate work can have a different calculated target. The durable identity
must describe the cause of the action, not its calculated effect.

Cancellation follow-ups also consumed the root replacement budget through
separate in-memory reservation and persistence operations. Concurrent sources
could race the cap, and a crash could separate child creation, flat lineage,
count consumption, and the fact that the source had been decided.

## Evidence From the Reviewed Checkout

- `OrderEngine` owns authenticated terminal-event classification and ordinary
  follow-up policy.
- `StealthOrderManager` owns normalized hidden-child strategy construction and
  root-strategy inheritance.
- `database.order` owns canonical row locking and transaction scope.
- Internal placement identity is `client_order_id`; Coinbase `order_id` is an
  exchange API identifier and corroborating audit evidence.
- Parent/child history is deliberately flat: every execution child links to
  the original root even when a later child caused it.
- `ClaimLedger` is process-local and intentionally disposable.
- Fresh deployments contain no historical state. Explicit existing-state
  deployments preserve the durable decision table; economic fields and flat
  lineage alone still cannot safely reconstruct a unique historical terminal
  cause.

## Accepted Decision

The durable idempotency key is:

```text
(source placement client_order_id, FollowUpKind)
```

`FollowUpKind.FILLED` and `FollowUpKind.CANCELLED` are separate namespaces.
Coinbase `order_id` is stored when present and checked on replay, but it is not
the internal key. The first final decision for a key is immutable.

The final-decision vocabulary is `TerminalFollowUpDecision`:

- `CHILD_CREATED`
- `POLICY_DISABLED`
- `OPERATOR_STOPPED`
- `EXTERNAL_ORDER`
- `UNPROFITABLE`
- `REPLACEMENT_CAP_EXHAUSTED`
- `ROOT_MOVED`

A transient inability to classify, persist, or hydrate is not a final
decision. It releases the local claim and remains retryable. A replay that
conflicts with stored root, stealth-owner, or exchange corroboration pauses
origination rather than rewriting the first decision.

## Ownership and Invariants

| Concern | Owner and invariant |
|---|---|
| Terminal cause and policy classification | `OrderEngine`; one durable decision per source placement and kind |
| Hidden-child strategy normalization | `StealthOrderManager`; root strategy remains authoritative |
| Durable transaction and cap serialization | `database.order.commit_terminal_follow_up_creation` |
| Persistence boundary | Required `TerminalFollowUpPersistence`, implemented by `DatabaseOrderPersistenceAdapter` |
| Internal identity | Source and child `client_order_id`; exchange `order_id` is corroboration only |
| Hierarchy | Child `order_parent.parent_order_id` and stealth `parent_order_id` point directly to the original root |
| Local concurrency | `ClaimLedger` is only a fast same-process guard; it is never recovery evidence |
| Cancellation budget | Root row count is checked and incremented in the child transaction |
| Filled follow-up | Does not consume or obey the cancellation replacement cap |

Every managed child commit requires a durable `order_parent` row whose terminal
status matches the requested `FollowUpKind`, whose execution owner matches the
source stealth order, and whose flat root matches the request. Every no-child
decision still requires the source parent row to exist. External terminal
handling creates its durable external parent row before recording
`EXTERNAL_ORDER`.

## Internal Typed Contract

`TerminalFollowUpOrigin` carries the durable source key, optional exchange
corroboration, source stealth owner, and flat root. `TerminalFollowUpChildIntent`
carries the fully normalized hidden child. `TerminalFollowUpCommitResult`
returns the immutable decision, optional committed child, optional committed
root replacement count, replay status, and identity-conflict status.

`TerminalFollowUpPersistence` exposes exactly three operations:

1. read an existing decision;
2. record a final no-child decision; and
3. atomically commit a managed child and its decision.

The bridge and manager return the typed result. They do not publish a generated
child ID as success before the database transaction commits.

## Failure and Transaction Semantics

For managed `CHILD_CREATED`, one PostgreSQL transaction:

1. locks the source `order_parent` row;
2. replays an existing decision if present;
3. verifies terminal status, external provenance, execution owner, and flat
   root;
4. locks the root row when it is distinct from the source;
5. locks and verifies the source stealth row and durable operator-stop state;
6. for `CANCELLED`, checks the root cap under that lock;
7. inserts the hidden stealth child and pending flat `order_parent` child;
8. for `CANCELLED`, increments the root replacement count; and
9. inserts the `CHILD_CREATED` decision.

Any failure rolls back all child, lineage, count, and decision writes. A unique
race re-reads and returns the committed winner when possible. A no-child final
decision is inserted once and replayed thereafter. Completed root movement is
recorded as `ROOT_MOVED`, suppressing later cancellation replay.

After commit, the engine hydrates the durable child into disposable memory. It
closes and discards the local claim only when the result can be published;
later delivery replays the database decision. Missing or conflicting durable
state pauses origination and releases the claim so recovery can retry; it never
creates a substitute child.

## Scope

- Ordinary authenticated `FILLED` and `CANCELLED` follow-up paths.
- Durable decision schema and fresh-schema bootstrap verification.
- Required persistence-port composition in runtime and supported diagnostics.
- Atomic hidden-child, flat lineage, cancellation count, and decision commit.
- Exact replay, concurrent cancellation-cap, rollback, and recovery tests.
- Living documentation and repository-graph evidence.

## Non-Goals

- No replacement partial-fill strategy or factual execution-progress redesign.
- No hotpoint durability change.
- No durable lifecycle-audit outbox.
- No UI, JSON-RPC, CLI, or Coinbase protocol change.
- No economic-value duplicate matching or deterministic child-ID-only scheme.
- No broad rewrite of ordinary stealth-order creation.
- No historical inference or backfill of terminal decisions.
- No deployment-mode change within this design and no destructive database
  action.

## Alternatives Rejected

- **Process-local claim only:** cannot survive restart.
- **Deterministic child ID only:** detects a collision but does not preserve a
  no-child decision, root count, or complete transaction outcome.
- **Price/size/side matching:** confuses legitimate repeated moves and misses
  economically different recalculations of the same cause.
- **One namespace for all terminal events:** incorrectly makes `FILLED` and
  `CANCELLED` mutually suppress one another.
- **Separate child/count/decision writes:** preserves the crash and race window.
- **Reconstructing historical decisions:** flat lineage and economic fields do
  not prove which terminal placement caused a child.

## Blast Radius

- Domain: enum and three immutable result/intent models.
- Execution: engine terminal handlers, bridge result contract, manager child
  normalization, and removal of replacement-slot reservations.
- Persistence: one required protocol, adapter methods, canonical table, and
  atomic helper.
- Composition: `main.py`, stress harness, supported tests, and tracked manual
  diagnostics must inject the required capability.
- Deployment/schema: the canonical required-table count becomes 12; bootstrap
  and operator reset consume that same canonical list without parallel logic.
- Documentation/graph: execution ownership, data model, identifiers, recovery,
  tests, and task routes must describe the durable boundary.

No exchange request shape, operator transport, HTML/TypeScript client, public
command, or module-boundary debt exception changes.

## Acceptance Criteria

- A restart/replay for the same `(source client_order_id, kind)` returns the
  first decision and never creates another child.
- `FILLED` and `CANCELLED` decisions for the same source remain independent.
- Concurrent cancellation sources cannot exceed the root replacement cap.
- Filled follow-ups remain independent of that cancellation cap.
- A forced transaction failure leaves no child, lineage, count, or decision.
- Durable no-child decisions remain immutable.
- External ownership is persisted before its final decision.
- Failed post-commit hydration remains retryable and pauses origination.
- Fresh schema bootstrap proves the composite primary key and unique child
  reference.
- Full regression, compilation, diff checks, graph build/check, staging, and a
  one-line closeout commit pass.

## Open Decisions

None for this checkpoint. The factual execution-progress model and any future
partial-fill strategy require a separate reviewed design.

## Implementation Mapping

| Contract | Source evidence | Test evidence |
|---|---|---|
| Typed identity/results | `core/enums.py`, `core/models.py`, `core/execution_ports.py` | `tests/unit/test_stealth_order_persistence_adapter.py` |
| Atomic child and decision | `database/order.py::commit_terminal_follow_up_creation` | `tests/regression/test_replacement_slot_atomic_claim.py` |
| Required adapter/composition | `database/execution_persistence.py`, `main.py` | `tests/regression/test_execution_core_contract.py` |
| Engine replay/recovery | `core/order_engine.py` | `tests/regression/test_terminal_follow_up_recovery.py`, `tests/unit/test_filled_followup_dedup.py` |
| Manager/bridge typed handoff | `core/stealth_order_manager.py`, `bridges/stealth_order_bridge.py` | follow-up manager, scheduler, operator-stop, and flat-hierarchy regression suites |
| Canonical runtime schema | `database/schema.py`, `database/order.py` | `tests/regression/test_database_schema_bootstrap.py` |
