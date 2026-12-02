# Design Spec: Process-Boundary Reassessment

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Stage 9.4 single-process retention and architecture closeout approved on 2026-11-30; Stage 10.4 in-process lifecycle wake optimization approved on 2026-12-02 |
| Checklist or objective | Modular-monolith checklist item 9, Stage 9.4 |
| Last evidence review | 2026-12-02 clean five-repetition Stage 10.4 comparison at `3a570745` |
| Implementation | Stage 9.4 no-split closeout remains authoritative; Stage 10.4 removed measured idle lifecycle delay inside the existing process |

## Problem

The project deferred deployment-unit extraction until its in-process ownership,
transactions, failure semantics, and durable messaging were explicit. Those
boundaries are now materially stronger: public market data is instance-owned,
operator commands cross `ExecutionCore`, reconciliation uses injected readers,
and every supported stealth lifecycle producer commits canonical state with a
durable PostgreSQL outbox transition.

That progress does not by itself justify another process. A process boundary
adds independent startup, shutdown, supervision, health, security, transport,
replay, backpressure, and deployment obligations. Stage 9.4 therefore
reassesses the current candidates against concrete operational need and those
failure contracts instead of treating service extraction as the expected
outcome of modularization.

## Evidence From the Current Checkout

### One owned runtime and deployment unit

- [`main.py::build_application_runtime`](../../main.py) constructs the REST and
  WebSocket adapters, persistence adapters, engine, stealth owners, public
  market-data component, lifecycle dispatcher, `ExecutionCore`, and operator
  transport in one object graph.
- [`main.py::_run_application`](../../main.py) owns the ordered startup barrier,
  registers the stop hooks, starts lifecycle delivery before stealth hydration,
  keeps operator ingress alive through drain, and closes it only after the
  controller reaches its terminal state.
- [`scripts/deploy_runtime.sh`](../../scripts/deploy_runtime.sh) starts and
  supervises one `python -m main` child and proves health through the embedded
  operator transport. It has no multi-process readiness or rollback contract.

### Lifecycle delivery is the closest candidate

- [`business/stealth_lifecycle_delivery.py`](../../business/stealth_lifecycle_delivery.py)
  consumes only the narrow `StealthLifecycleDeliveryPersistence` port. Its
  PostgreSQL lease, retry, quarantine, exact requeue, and idempotent projection
  semantics do not require mutable engine memory.
- [`database/order.py`](../../database/order.py) uses `FOR UPDATE SKIP LOCKED`,
  stable event identity, per-`client_order_id` ordering, and atomic projection
  plus acknowledgement. An expired lease is recoverable after worker loss.
- The current dispatcher nevertheless shares the process-owned database client,
  reports thread liveness directly through `ExecutionCore`, receives an
  in-memory wake-up after exact requeue, and participates directly in the
  startup and shutdown controller. There is no durable worker registration or
  heartbeat, independent entrypoint, supervisor contract, or tested
  multi-process cleanup/claim lock interaction.

Expected projection defects are already isolated from trading state. No
current repository evidence establishes enough delivery load, cursor
contention, release independence, or availability benefit to justify adding
those operational contracts. If serialized database access becomes the first
measured constraint, a dedicated database connection is a smaller option that
must be reviewed before a process split.

### Other candidates are not transport-ready

- [`business/public_market_data.py`](../../business/public_market_data.py)
  owns bounded queues and health, but its ordered ticker worker synchronously
  calls strategy evaluation, continuity handling, anchor repricing, fee-volume
  signals, telemetry, metrics, and operator projection. Some calls occur under
  the component's ticker lock and return values affect later side effects. A
  process split would require a new ordered market-event contract whose loss
  and recovery semantics preserve the existing continuity boundary.
- [`dashboard_server.py`](../../dashboard_server.py) is a narrow transport over
  `ExecutionCore`, but its JSON-RPC request UUID is correlation-only. The
  protocol explicitly advertises no generic idempotent replay, and the current
  supported browser route is identity/origin-authenticated through private
  Tailscale Serve while the Python listener remains loopback-only. That secure
  network hop still cannot safely retry an indeterminate mutation without a
  durable command identity.
- [`core/periodic_reconciler.py`](../../core/periodic_reconciler.py) uses an
  injected read capability, but its report callback directly requests
  authoritative execution work and can pause the runtime. Startup
  reconciliation is also part of the engine readiness barrier. There is no
  durable repair-command handoff.
- Authenticated user-feed reduction, strategy evaluation, order placement and
  cancellation, exact fill effects, flat parent/child lifecycle, and stealth
  lifecycle truth still share per-order ordering, runtime admission, in-memory
  ownership, and canonical database transactions. Splitting any of those
  owners would introduce distributed mutation authority.

### Static modularity is necessary but insufficient

[`module_boundaries.toml`](../../module_boundaries.toml) freezes zero reverse
imports, zero runtime import cycles, 19 broad constructor capabilities, and
five reflection signatures. The empty import-debt groups and narrow ports make
future extraction reviewable, but static import direction cannot establish
cross-process idempotency, delivery ordering, liveness, or operational need.

## Accepted Decision

Retain one modular-monolith runtime process. Stage 9.4 completes checklist item
9 by recording that reassessment; it does not create a service merely because
an internal interface now exists.

The lifecycle dispatcher is the first future extraction candidate because its
durable PostgreSQL handoff and idempotent consumer already exist. It remains
in-process until a measured trigger justifies the additional readiness,
supervision, health, locking, and deployment contracts. Public market data is
the next structural candidate only after its synchronous strategy boundary is
redesigned deliberately. The operator gateway must wait for secure command
identity and replay semantics. Reconciliation and every authoritative trading
mutation owner remain in the engine process.

Delivered lifecycle-outbox retention and permanent event-ID deduplication stay
deferred. They are not prerequisites for this no-split decision and must not be
silently bundled into a future extraction.

## Reassessment Triggers

Reopen process extraction only when at least one measured requirement cannot
be met cleanly inside the current process:

1. sustained database or cursor contention attributable to lifecycle delivery;
2. delivery lag or backlog requiring independent worker scaling;
3. CPU, memory, or connection pressure requiring independent scaling;
4. an explicit availability objective requiring one component to survive or
   restart independently;
5. a security or trust-zone requirement for remote operator clients;
6. a justified need for independent release cadence or deployment ownership.

Code organization, thread count, or the existence of a protocol alone is not a
trigger.

### Stage 10.4 confirmation of the no-split decision

The first measured lifecycle bottleneck did not require extraction. An
approved shared post-commit wake hint reduced identical-workload idle append-
to-claim p95 from 1,010.755 ms to 1.380 ms while retaining the one-second
durable poll, exact projection/recovery behavior, and zero thread/file-
descriptor growth. The clean report at `3a570745` passed all five workloads
with zero violations and zero exchange calls. This is the smaller in-process
remedy required by the reassessment rule, not a production SLO or evidence for
independent worker deployment.

## Required Contract Before Any Future Split

Every proposed deployment boundary must receive its own focused review and
implementation approval. At minimum it must define and prove:

1. one authoritative mutation owner and one transport contract;
2. stable internal `client_order_id` partitioning and ordering, with exchange
   `order_id` confined to exchange-facing evidence;
3. bounded queues, backpressure, overload behavior, and recovery after loss;
4. durable or otherwise replay-safe commands and idempotent consumers;
5. worker registration, heartbeat, readiness, liveness, and stale-worker
   detection owned outside the worker's memory;
6. retry, dead-letter or quarantine, exact repair, and observability semantics;
7. multi-process database-lock, lease, cleanup, shutdown, and restart tests;
8. deployment supervision, signal forwarding, partial-start rollback, health
   aggregation, and release validation;
9. authentication and authorization before exposing an operator command
   boundary outside the current trusted loopback deployment.

## Ownership and Invariants

- `main.py` remains the sole process composition root and
  `scripts/deploy_runtime.sh` remains the single-runtime launcher.
- `OrderEngine` remains the authoritative execution-lifecycle host.
- `StealthOrderManager` and `StealthOrderBridge` retain managed strategy and
  exchange-placement lifecycle ownership.
- `PublicMarketDataComponent`, `OperatorWebSocketTransport`, reconciliation,
  and `StealthLifecycleDispatcher` retain their current in-process ownership.
- PostgreSQL remains the durable owner of canonical trading state and lifecycle
  outbox evidence.
- Internal identity remains `client_order_id`; the flat root/child hierarchy,
  enum vocabulary, lock ownership, and one-code-path rule are unchanged.

## Public Contract

No public or internal runtime contract changes. There is no new entrypoint,
process, port, environment variable, message schema, operator method, health
shape, or command replay promise. The existing loopback JSON-RPC surface,
startup-paused deployment, and lifecycle-delivery health/requeue behavior
remain authoritative.

## Failure and Transaction Semantics

No failure or transaction behavior changes. Canonical lifecycle producers keep
their caller-owned database transactions; the dispatcher keeps leased,
at-least-once delivery and atomic projection acknowledgement; expected
projection failures remain isolated from trading; the runtime controller keeps
the single startup and drain authority; and operator correlation IDs remain
non-idempotent transport correlation only.

## Scope

- Durable record of the candidate assessment and no-split decision.
- Explicit future extraction prerequisites and measurable reassessment
  triggers.
- Living architecture, dependency, checklist, design-index, agent-state, and
  repository-graph reconciliation.
- Removal of the obsolete claim that lifecycle audit still uses synchronous
  fail-soft callbacks.

## Non-Goals

- No process, service, worker executable, broker, IPC, socket, or network API.
- No runtime, schema, migration, database-data, deployment, bootstrap, reset,
  configuration, UI, CLI, authentication, or Coinbase behavior change.
- No dedicated database connection or connection-pool change.
- No lifecycle outbox purge, permanent identity ledger, historical backfill,
  general repair command, or secondary reveal-history durability.
- No cleanup of the separate stale `check_fill_parents.py` diagnostic.

## Alternatives Rejected

### Extract lifecycle delivery now

This is technically the least unsafe candidate, but it has no demonstrated
operational payoff. It would require a second entrypoint, independent worker
health, cross-process requeue wake-up semantics, deployment supervision, and
concurrent database-lock coverage. Thread-level error isolation already
contains ordinary projection failures.

### Extract public market data first

Instance ownership and bounded queues are present, but the current strategy
sink is a synchronous ordered application interface rather than a serialized
event contract. Moving it across a process now would either add request/response
latency to every ticker or create a second strategy-ordering implementation.

### Extract the operator gateway first

The transport is structurally narrow, but a separate gateway would turn direct
calls into remote commands before durable command replay and authentication
exist. Correlation IDs cannot be reinterpreted as mutation identities.

### Extract reconciliation or trading owners

Reconciliation still participates in startup admission and direct repair
routing. Trading owners share per-order ordering, in-memory truth, exchange
actions, and atomic persistence. Splitting them would create distributed
authority before a durable command/effect protocol exists.

### Introduce a general broker or microservice suite

There is no measured independent-scaling or availability requirement. A broker
would add another operational dependency without replacing PostgreSQL's current
canonical transaction or the direct high-frequency strategy path.

## Stage 9.4 Blast Radius

This is a documentation-only architecture closeout. It changes no runtime
source, tests, schema, configuration, deployment script, operator protocol, or
database state. The affected tracked artifacts are this design spec, its index,
living architecture and dependency references, the durable checklist/handoff,
and curated/generated repository-graph evidence.

## Acceptance Criteria

1. The durable spec records the reviewed candidates, decision, prerequisites,
   triggers, invariants, and non-goals without claiming a process was created.
2. Living references and the modular-monolith checklist state that Stage 9.4
   retains one process and closes item 9.
3. No active documentation claims lifecycle audit still uses the retired
   synchronous fail-soft producer.
4. Delivered-row purge and every future extraction remain separately gated.
5. The complete local non-external test gate, `git diff --check`, and repository
   graph build/check pass.
6. The task ends in one tracked commit and is not pushed.

## Open Decisions

None for Stage 9.4. Any future trigger starts a new investigation and requires
its own operator decision before implementation.

## Implementation Mapping

- Composition and lifecycle: [`main.py`](../../main.py)
- Current deployment owner: [`scripts/deploy_runtime.sh`](../../scripts/deploy_runtime.sh)
- Lifecycle delivery: [`business/stealth_lifecycle_delivery.py`](../../business/stealth_lifecycle_delivery.py), [`core/execution_ports.py`](../../core/execution_ports.py), and [`database/order.py`](../../database/order.py)
- Public market-data boundary: [`business/public_market_data.py`](../../business/public_market_data.py) and [`business/market_data_ports.py`](../../business/market_data_ports.py)
- Operator boundary and replay contract: [`dashboard_server.py`](../../dashboard_server.py), [`operator_api/protocol.py`](../../operator_api/protocol.py), and [`core/execution_core.py`](../../core/execution_core.py)
- Reconciliation boundary: [`core/startup_reconciler.py`](../../core/startup_reconciler.py) and [`core/periodic_reconciler.py`](../../core/periodic_reconciler.py)
- Executable dependency boundary: [`module_boundaries.toml`](../../module_boundaries.toml)

## Closeout Evidence

On 2026-11-30 the complete local non-external gate passed 2,121 tests with 17
skipped and 11 external tests deselected. `git diff --check` and repository-
graph build/check pass. The graph records 378 files, 9,217 symbols, 1,703
indexed tests, and 221 semantic records with no parse findings, fatal errors,
history-snapshot errors, or mismatches. No runtime source, schema,
configuration, deployment script, operator contract, or database state changed.
