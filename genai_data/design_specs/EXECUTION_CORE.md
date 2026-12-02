# Design Spec: Execution Core Command/Query Boundary

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Accepted 2026-11-26; stages 5.1-5.4A approved 2026-11-27; stages 5.4B.1-5.4B.4 and 5.4C.1-5.4C.4 approved 2026-11-28; stages 5.4C.5, 5.5, 5.6, and 7.1-7.4 approved 2026-11-29; execution-product admission amendment approved 2026-11-30 |
| Checklist or objective | Modular-monolith boundary checklist items 5 and 7 |
| Last evidence review | 2026-11-30, public-source/execution-product routing admission review based on `27359689` |
| Implementation | Stages 5.1-5.6 and 7.1-7.4 complete; checklist items 5 and 7 complete |

> This spec records the implemented item-5 design. Current behavior is
> established only by the implementation mapping and tests below. The
> separately approved durable
> follow-up-origination checkpoint is specified in
> `TERMINAL_FOLLOW_UP_ORIGINATION.md`.
> Historical Stage 5.3/5.4B.2 descriptions of the synchronous stealth
> lifecycle hook are superseded by the implemented Stage 9.2C atomic producer
> cutover in `DURABLE_STEALTH_LIFECYCLE.md`; the remaining WebSocket, fill, and
> placement hook contracts are unchanged.

## Problem

The current runtime has authoritative execution owners, but its application
commands and queries are not expressed through one transport-neutral boundary.
The embedded dashboard performs application work directly, mutable runtime
state can escape through shallow query copies, and execution modules import
dashboard, persistence, exchange, and global-hook capabilities in the reverse
direction of the intended modular-monolith dependency map.

A future secure CLI or console command client would otherwise have to duplicate
dashboard behavior, including its admission, validation, ownership, and error
rules.

## Evidence From the Current Checkout

- `main.py::build_application_runtime` is the sole composition root and already
  constructs the shared REST client, `OrderBook`, `StealthOrderManager`,
  `StealthOrderBridge`, `ExecutionCore`, `OrderEngine`, and `RuntimeController`.
- `StealthOrderManager.create_stealth_order` declares the manager path to be the
  only creation path and models a conventional order as an immediate reveal.
- `StealthOrderBridge` coordinates spans, schedules, and serialized manager
  access. Stage 5.1 routes both its query and the manager's serializable query
  through one manager-owned deep-detachment path; neither result shares nested
  authoritative dictionaries.
- `OrderEngine` owns exchange event processing, fills, follow-ups, and
  parent/child execution behavior. Stages 5.3 and 5.4C.3 remove its dashboard,
  integration-registry, and parent/lineage database-module capabilities. Stage
  5.4C.4 replaces cumulative-observation fill decomposition with authoritative
  REST execution convergence; the incomplete partial-fill strategy remains
  retired. Stage 5.4C.5 moves Hotpoint persistence behind its required port.
  Stage 5.5 removes the engine's exchange import and credential capabilities;
  it consumes required public/private WebSocket factory and client ports.
- `RuntimeController.track_admitted_inflight` provides the atomic
  admission-and-registration boundary. Stage 5.2 routes all six supported
  dashboard-originating strategy commands through it under one application
  command category; the unsupported raw-placement path remains removed.
- `dashboard_server.py` currently handles 18 supported request types; six are
  classified locally as originating work.
- `module_boundaries.toml` assigns no remaining reverse import to checklist
  item 5. At the Stage 5.6 closeout checkpoint, the repository-wide frozen
  totals were eight reverse imports, zero cycles, 23 broad capabilities, and
  six reflection signatures.
- Constructor changes are broad even when production wiring is small:
  `OrderEngine` has 15 executable construction sites and two documentation
  examples; every executable site now supplies the required WebSocket factory
  in addition to its persistence ports.
- Stage 5.4A removed the unused `ConditionalExecutionWrapper`, its wrapper-only
  `OrderInterceptionLayer`, their tests/manual demonstrations, and the exclusive
  `conditional_orders` schema. Managed stealth reveal conditions, fill-ledger
  behavior, and active profitability validation remain intact.
- Stage 5.4B.1 restores the fill repository's missing instrument query and
  moves all fill-ledger SQL behind one narrow structural persistence port and
  retained `database.order` helpers. `main.py` supplies the concrete adapter;
  `OrderEngine` retains fail-soft repository initialization.
- Stage 5.4B.2 moves the event publisher's storage initialization and four
  independent audit write paths behind `OrderEventStreamPersistence`, supplied
  by the same adapter. Synchronous hook ordering, fail-soft behavior, and
  per-helper transaction scope remain unchanged.
- Stage 5.4B.3 moves the bridge's deterministic span-retry parent-row lookup
  behind `SpanParentOrderReader`, supplied by the same adapter. The lookup
  remains inside the all-rung lock scope and database errors remain fail-closed
  preflight failures.
- Stage 5.4B.4 injects `CancelledOrderMovePersistence` into `MoveManager` and
  `OrderEngine`. The manager contains no database import, the engine has one
  move-manager construction path, and the existing adapter delegates to the
  retained helpers using its explicit database client. The original boundary
  stage deliberately retained the existing multi-call transaction behavior;
  separately approved follow-ups now make both automatic and manual
  replacement creation atomic without changing that dependency direction.

The exact import-debt inventory remains authoritative in
`module_boundaries.toml`; this spec does not copy that list.

## Accepted Design

Introduce a lightweight in-process application boundary, provisionally named
`ExecutionCore`, using command/query separation without adopting full CQRS,
event sourcing, another process, or a network protocol.

`ExecutionCore` will:

- expose typed methods and result objects rather than generic string dispatch;
- apply shared application admission and validation rules for every transport;
- delegate lifecycle mutations to the existing authoritative bridge, manager,
  engine, and runtime controller;
- return immutable data-transfer objects or fully detached deep snapshots;
- use `client_order_id` for all internal tracking;
- contain no SQL, exchange SDK calls, hook-registry lookup, dashboard code, or
  lifecycle state machine; and
- be constructed in `main.py` from explicit dependencies.

The accepted placement contract requires that the ordinary application
placement command creates a managed limit order through the existing lifecycle,
using immediate reveal when no delayed or conditional strategy is requested. It
does not expose Coinbase's generic raw `create_order` capability. Market, stop,
bracket, TWAP, scaled, and other exchange order types remain unavailable until a
later design gives each type explicit local lifecycle, persistence,
reconciliation, cancellation, and recovery semantics.

The intended relationship is:

```text
dashboard now / secure CLI later
                |
          ExecutionCore
        commands | queries
            _____|_____
           |     |     |
        Bridge Manager Engine
           existing lifecycle owners

main.py injects persistence adapters, hooks, projection sinks,
the REST client, and the WebSocket factory.
```

## Ownership and Invariants

| Concern | Owner after the proposed change |
|---|---|
| Application command admission and transport-neutral dispatch | `ExecutionCore` |
| Runtime state transition and atomic in-flight registration | `RuntimeController` |
| Span coordination, scheduling, and serialized manager access | `StealthOrderBridge` |
| Strategy creation, reveal/rearm/move/cancel state machine, and its persistence ordering | `StealthOrderManager` |
| Exchange events, fills, follow-ups, and parent/child execution behavior | `OrderEngine` |
| Runtime object construction and adapter selection | `main.py` |
| Transport parsing, authentication, serialization, and connection handling | Dashboard now; future secure CLI adapter later |
| SQL implementation | Existing database modules behind narrow injected ports |

The facade must not move or duplicate lifecycle and transactional writes. Flat
parent/child hierarchy, root strategy authority, existing lock ownership,
single-code-path behavior, and the `client_order_id`/exchange-`order_id`
boundary remain non-negotiable.

## Public Contract

The exact method inventory will be finalized during an approved implementation
stage. All methods follow these rules:

- Each command has a typed request and typed success/failure result. Expected
  operational rejection is data, not an unclassified exception.
- Originating commands cross exactly one atomic application admission boundary.
  Internal reveal or hotpoint operations retain their established lifecycle
  guards; the design must prevent accidental nested registration.
- Cancellation, wind-down, queries, and appropriate administrative controls
  remain available while paused or draining according to current runtime rules.
- Active-state queries read from the authoritative in-memory owner and return
  immutable DTOs or deep detached snapshots. Historical and reconciliation
  queries are not smuggled through the active-state facade.
- Parent database-row CRUD is not proposed as a first-class application
  contract. A persistence row is not independently valid strategy behavior.
- Ordinary placement is a managed limit-order command. Immediate reveal provides
  conventional placement timing without bypassing local lifecycle ownership.
  The facade has no generic or unmanaged exchange-placement escape hatch.
- Authentication remains a transport-edge responsibility. The application
  boundary must still make it impossible for a transport to bypass admission,
  lifecycle, identifier, or ownership rules.

## Failure and Transaction Semantics

- `ExecutionCore` starts no database transaction. The existing lifecycle owner
  retains each transaction or ordered compensating sequence.
- Persistence ports are narrow, consumer-owned protocols. Their adapters call
  the existing `database.order` implementation; no SQL is copied into a new
  repository or facade.
- Admission and in-flight registration are atomic with respect to pause and
  shutdown. Either the state transition wins and rejects the command, or the
  command registers first and may finish as pre-existing work.
- Command results preserve a caller-supplied or generated `client_order_id` even
  when exchange placement fails or is indeterminate. Exchange `order_id` remains
  confined to exchange-facing operations and evidence.
- Stage 5 retained the then-existing fail-closed lifecycle behavior and
  best-effort stealth audit delivery. Checklist item 9 later replaced only the
  lifecycle producer/projection path with atomic outbox delivery.

## Scope

- A transport-neutral command/query contract and composition in `main.py`.
- Shared atomic admission for originating application commands.
- Detached active-state query results.
- Injected projection, hook, persistence, and WebSocket-factory ports required
  to retire all item-5 reverse imports.
- Migration of the legacy `order.py` compatibility path to the accepted facade.
- Retirement of `ConditionalExecutionWrapper` and its exclusive
  `conditional_orders` persistence, configuration, test, and manual-script
  surfaces. The implementation-stage review must also remove
  `OrderInterceptionLayer` if it still has no independent production caller;
  fill-ledger behavior, the managed `ProfitValidator`, and the managed stealth
  lifecycle remain in scope for preservation.
- The dashboard raw-placement handler has been retired by the approved
  operator-surface cleanup. The future facade ordinary-placement contract
  remains managed limit-only and must not reintroduce arbitrary exchange
  configuration forwarding.
- Focused tests, complete-suite validation, living documentation, boundary-debt
  updates, and repository-graph reconciliation.

## Non-Goals

- Extracting a separate process, service, queue, or network API.
- Full CQRS, event sourcing, or a generic command bus.
- Rewriting active lifecycle state machines or active persistence schemas. The
  deliberate removal of the dormant `conditional_orders` schema is cleanup, not
  a replacement lifecycle design.
- Extracting public market-data ownership; that is checklist item 6.
- Moving dashboard parsing and all read projections; that is checklist item 7.
- Reconciliation, historical audit repair, or broad database readers; that is
  checklist item 8.
- Durable lifecycle-audit messaging; that is checklist item 9.
- Designing the future CLI transport or its authentication mechanism.
- Supporting market, stop, bracket, TWAP, scaled, or any other exchange order
  type before that type has an approved managed-lifecycle design.

## Rejected Alternatives

- One large facade that absorbs lifecycle state, SQL, exchange calls, and hook
  dispatch: it would become a new god object and split existing ownership.
- A second placement implementation for a CLI: it violates the single-code-path
  rule and would reproduce the current dashboard inconsistency.
- Returning manager dictionaries through the facade: shallow copies leak mutable
  authoritative state.
- A generic `execute(command_name, payload)` API: it moves dashboard string
  dispatch into the core and discards type and capability boundaries.
- Premature service extraction: the in-process interfaces and failure semantics
  are not yet stable enough for distributed consistency.

## Staged Plan and Blast Radius

Each stage requires a fresh focused source/test search, blast-radius discussion,
and separate operator approval before source changes.

### 5.1 Contract and facade shell

Status: implemented and validated 2026-11-27.

Add the typed command/query boundary, detached query results, focused contract
tests, and explicit `main.py` composition. Move no lifecycle behavior and perform
no database or exchange call in the facade.

Approved scope refinement: stage 5.1 exposes runtime status, pause, resume, and
detached active stealth-order queries only. It deliberately exposes no
originating placement or strategy command before stage 5.2 supplies the atomic
application-admission boundary. Detached order results are caller-owned but are
not advertised as a transactionally coherent multi-order database snapshot.

Primary blast radius: one new execution module, `main.py`, the runtime aggregate,
focused tests, documentation, and graph records.

### 5.2 Atomic application admission

Status: implemented and validated 2026-11-27.

Route originating facade commands through the controller's atomic admission
boundary. Preserve the intentional paused/draining availability of cancellation,
queries, and wind-down operations. Audit internal guards to prevent double
registration.

Primary blast radius: command methods, runtime-controller categories,
dashboard/future-adapter behavior, pause/shutdown race tests, and in-flight
metrics.

### 5.3 Projection and hook ports

Status: implemented and validated 2026-11-27.

Inject a typed execution projection sink and explicit hook capabilities into
`OrderEngine` and the manager. Compose dashboard and no-op adapters in `main.py`.
Preserve callback ordering and current best-effort audit behavior.

Primary blast radius: `OrderEngine`, `StealthOrderManager`, `main.py`, dashboard
publication adapters, integration registries, and their numerous fixtures.

### 5.4 Persistence ports and dormant conditional cleanup

#### 5.4A Dormant lifecycle retirement

Status: implemented and validated 2026-11-27.

Remove `ConditionalExecutionWrapper`, its wrapper-only
`OrderInterceptionLayer`, and their exclusive persistence, configuration,
test, and manual-tool surfaces. Reduce the fresh canonical schema from 12 to 11
required tables without issuing a destructive migration. Preserve managed
stealth reveal conditions plus active fill-ledger, lot, threshold, and
profitability behavior.

#### 5.4B Peripheral persistence ports

Status: 5.4B.1-5.4B.4 implemented and validated 2026-11-28.

Define narrow consumer-owned persistence protocols for the bridge, fill
ledger, move manager, and event stream. Consolidate existing fill-ledger SQL
behind retained database functions, implement a structural persistence adapter,
and compose it in `main.py` without changing failure or transaction semantics.

##### 5.4B.1 Fill-ledger persistence port

`FillLedgerPersistence` is a consumer-owned structural protocol.
`DatabaseOrderPersistenceAdapter` delegates its six operations to retained
`database.order` helpers and adds no SQL or transaction scope. The repository
again implements `get_fills_by_instrument`, all query variants share canonical
database functions, and inserts preserve the explicit reconciliation status.
An idempotent duplicate remains success; a strict adapter failure remains false
at the repository boundary; the compatibility database helper retains its
historical fail-soft default.

`main.py` constructs one adapter from the canonical `DB_CLIENT` and passes its
fill capability explicitly into `OrderEngine`. The engine still catches
repository initialization failure and continues without lot tracking. The
remaining bridge and move persistence ports are separately gated as
5.4B.3-5.4B.4.

##### 5.4B.2 Event-stream persistence port

`OrderEventStreamPersistence` is a consumer-owned structural protocol with one
storage-initialization operation and four independent append/update operations.
`DatabaseOrderPersistenceAdapter` preserves the publisher's existing five-call
DDL sequence and delegates every write to the retained `database.order`
helpers using its explicit database client.

`OrderEventStreamPublisher` contains no database import or broad module-shaped
capability. It still generates event IDs and idempotency keys, normalizes event
payloads, and invokes event, lifecycle-history, conditional snapshot, and
latest-marker writes in the established order. Each operation remains
best-effort and retains its own existing transaction/failure boundary; this
stage deliberately adds no transaction, outbox, retry, or durability claim.

`main.py` passes the same concrete adapter as both the fill-ledger and event
stream capability. Runtime storage initialization still includes reveal-history
and the legacy-named compatibility progress helper even though their ownership is
broader than the publisher; removing that compatibility coupling requires the
reviewed execution-progress/startup redesign.

##### 5.4B.3 Span parent-order reader

`SpanParentOrderReader` is a one-operation consumer-owned structural protocol.
`StealthOrderBridge` requires it explicitly and uses it only while verifying
that an existing deterministic span rung still agrees with its canonical
`order_parent` row. The read remains inside the established all-rung action-lock
scope; a missing row remains a conflict and a lookup exception remains a
preflight failure that prevents new writes.

`DatabaseOrderPersistenceAdapter` delegates the lookup to the retained
`database.order.get_parent_order` helper with its explicit database client.
The helper retains its module-client default for existing callers, SQL,
exception mapping, cursor lock, and per-call transaction behavior. `main.py`
passes the same adapter already used for fill-ledger and event-stream
persistence. The dormant bridge-local reveal-history save stub is not part of
this port; manager-owned reveal-event recording remains the active path.

##### 5.4B.4 Cancelled-parent move persistence

`CancelledOrderMovePersistence` is a consumer-owned structural protocol for
the exact parent lookup, atomic manual creation, move audit/history, and
pending-move operations used by `MoveManager`. The manager requires that
capability and contains no database import or module-global fallback.
`OrderEngine` also requires the capability and constructs `MoveManager` through
one private factory used by both manual and cancel-triggered paths.

`DatabaseOrderPersistenceAdapter` delegates eight operations to the retained
`database.order` helpers with its explicit database client. The former separate
manual parent-create and move-audit capabilities are one
`create_manual_order_move` capability. `main.py` passes the same adapter already
used for fill-ledger, event-stream, and span persistence.

The stage originally removed only the unreachable duplicate tail in
`execute_pending_move_for_order`; at stage completion it did not repair or
reinterpret active move behavior. A separately approved follow-up now gives
automatic pending execution one exact-row atomic finalizer and routes the
engine precheck through the injected capability. A later focused review removed
the stale claim that root status proves move eligibility: status belongs to the
individual execution row, not the aggregate flat strategy chain. The approved
manual follow-up then replaces the two independently committed writes with one
transaction that inserts the new root and completed audit together. A later
approved command-safety follow-up requires a canonical
`manual_move_command_id`, fingerprints the normalized immutable request, and
returns typed created/replayed/already-moved/conflict/not-found outcomes. Exact
retries return the original durable IDs; changed ID reuse conflicts. Manual and
automatic completion share the original parent row as their transaction mutex,
while partial unique indexes guard unfinished pending intent and non-null manual
command identity separately. The implementation publishes to memory only after
commit, preserves plural completed history, and adds no exchange placement,
status guard, operator transport, or one-completed-row-per-root constraint. The
completed-history point reader excludes pending rows, and premarking reuses that
structural guard; plural audit history still contains both row types.

#### 5.4C Authoritative-owner persistence ports

Status: stages 5.4C.1-5.4C.5 implemented. The prerequisite review retired the
incomplete partial-fill strategy. Stage 5.4C.4 replaces, rather than ports, the
invalid synthetic cumulative-progress path.

Define narrow manager and engine persistence protocols, move their raw SQL and
module-shaped database access behind the retained database implementation.
Preserve lock ownership, fail-closed creation ordering, atomic database guards,
and best-effort audit policy. A fresh review rejected one monolithic port and
split the work by owner and failure policy:

1. Remove the dead `OrderBook.db_module` capability.
2. Move manager-owned stealth and parent persistence behind typed capabilities,
   including the bridge reconciliation query that currently reaches through the
   manager's raw client.
3. Move engine parent/lineage persistence behind a typed capability after a
   focused decision on the unused adoption path and ineffective dynamic child
   duplicate probe. Implemented.
4. Replace the WebSocket-observation/authoritative-fill model, then move the
   resulting progress and audit persistence behind dedicated capabilities. Do
   not restore the retired strategy, preserve synthetic per-match assumptions,
   or make their write ordering an accidental requirement. Implemented.
5. Move optional hotpoint persistence behind its own capability and retire the
   remaining engine-to-database import debt.

Stage 5.4C.1 removes the database-module constructor argument, storage,
property, and setter from `OrderBook`; removes the engine assignment and
composition/stress-harness wiring; and deletes tests that asserted the dead
surface. No SQL, schema, database call, transaction, lock, lifecycle ordering,
or `OrderEngine.db_module` behavior changes. The frozen totals remain 11
reverse imports, zero cycles, 31 broad capabilities, and seven reflection
signatures; the order-book capability no longer lists `db_module`, and the
engine database module no longer escapes through assignment.

Stage 5.4C.1 validation: the complete local non-external gate passed 1,931
tests with 17 skipped and 11 external tests deselected. Repository-graph
build/check passed with 459 files, 8,786 symbols, 1,578 indexed tests, and 192
semantic records.

Stage 5.4C.2 introduces required consumer-owned `StealthOrderPersistence` and
`StealthParentPersistence` protocols. `StealthOrderManager` retains lifecycle
ordering, normalization, serialization, hydration, price validation, locks,
cache publication, and failure policy, but contains no database import, raw
SQL, or raw database-client capability. The existing
`DatabaseOrderPersistenceAdapter` implements both protocols by delegating to
canonical `database.order` helpers with its one explicit client; it adds no
transaction boundary. `main.py` supplies the same adapter instance for both
capabilities.

Bridge active-ID reconciliation now calls the manager-owned persisted-active-ID
query instead of reaching through the manager to a raw client. The bridge's
redundant post-reveal call, dead reveal-recording method, and no-op persistence
stub are removed; manager-owned reveal-history UPSERT remains the sole active
path. Component-local stealth schema ensure remains but is routed through the
injected capability. This stage deliberately does not combine creation writes,
repair reveal/move pre-insert policy, change schema/data, or move engine,
partial-fill, or hotpoint persistence. The frozen totals are 10 reverse
imports, zero runtime import cycles, 30 broad capabilities, and seven
reflection signatures.

Stage 5.4C.2 validation: the complete local non-external gate passed 1,935
tests with 17 skipped and 11 external tests deselected. Python compilation and
`git diff --check` passed. Repository-graph build/check reported 461 files,
8,846 symbols, 1,582 indexed tests, and 192 semantic records with no parse
findings, fatal errors, or mismatches.

Stage 5.4C.3 introduces the required consumer-owned
`EngineParentPersistence` protocol. It exposes only the five parent/flat-
lineage operations the engine uses: point and complete-row reads, parent-row
insertion, replacement-count increment, and guarded placement/logical status
projection. `OrderEngine` no longer accepts or stores the `database.order`
module. `main.py` supplies the same `DatabaseOrderPersistenceAdapter` instance
used by the other execution persistence ports, and the adapter delegates to
the canonical helpers with its explicit database client. Existing SQL,
transaction scope, lock scope, call ordering, memory-before-database behavior,
return conventions, and failure policies remain unchanged.

The stage also removes the dynamic child-duplicate probe whose backing
`order_child` implementation no longer existed, the unused child/stealth
adoption paths that contradicted the flat no-reparenting contract, their
unsupported operator/manual tools, the phantom `order_child` inspection path,
and the now-unused `tabulate` dependency. It changes no table, stored row,
deployment flow, operator protocol, UI, partial-fill behavior, or hotpoint
behavior. The frozen totals are 10 reverse imports, zero runtime import cycles,
29 broad capabilities, and seven reflection signatures; the remaining reverse
imports are intentionally assigned to stages 5.4C.4 and 5.4C.5.

Stage 5.4C.3 validation: the complete local non-external gate passed 1,938
tests with 17 skipped and 11 external tests deselected. Python compilation,
`git diff --check`, and repository-graph build/check passed. The graph reports
455 files, 8,822 symbols, 1,585 indexed tests, and 194 semantic records with no
parse findings, fatal errors, or mismatches.

Partial-fill retirement prerequisite (2026-11-28): the incomplete Python
follow-up strategy and its public configuration were removed. This included its
carry/minimum-size allocation state, child factory, parent policy column,
strategy-specific events, UI/operator fields, and feature tests. At that
checkpoint the compatibility cumulative-delta tracker, synthetic fill-ledger
write, match audit, and terminal progress cleanup remained temporarily; Stage
5.4C.4 now removes them. The prerequisite itself did not authorize either that
stage or a replacement partial-fill feature. Terminal origination durability is
specified separately in `TERMINAL_FOLLOW_UP_ORIGINATION.md`.
Validation passed Python compilation, `git diff --check`, and the complete local
non-external gate with 1,918 passed, 17 skipped, and 11 external tests
deselected. Repository-graph build/check passed at 454 files, 8,760 symbols,
1,567 indexed tests, and 194 semantic records with no parse findings, fatal
errors, or mismatches. The executable boundary contract is now 10 reverse
imports, zero cycles, 28 broad capabilities, and seven reflection signatures.

Durability checkpoint completed separately after 5.4C.3: ordinary terminal
follow-ups now use `(source placement client_order_id, FollowUpKind)` as their
durable identity. The first final decision is immutable, while managed child,
flat lineage, cancellation replacement-count consumption, and the decision
commit in one PostgreSQL transaction. `ClaimLedger` remains only a disposable
same-process guard. See `TERMINAL_FOLLOW_UP_ORIGINATION.md` for the reviewed
failure, replay, and non-goal contract. At that checkpoint factual-progress
stage 5.4C.4 still required its own approval.

##### 5.4C.4 Authoritative execution reconciliation

Advanced Trade user-channel order messages carry cumulative projections rather
than individual fill identity. Delivery is not guaranteed, terminal status is
not an end-of-stream barrier, and a later order update may advance cumulative
fields after an earlier update reported zero remaining quantity. Subscription
snapshots are convergence evidence, not historical fill replay; recovery must
not depend on whether Coinbase includes recent terminal orders. Advanced Trade
REST historical fills are the authoritative source for exact executions. FIX
is unavailable to the operator and is not a proposed migration target.

The implementation establishes these contracts:

- `OrderExecutionObservation` rows are atomically appended to
  `order_observation_audit` and merged into monotonic provisional fields in
  `order_execution_state`. They never insert a fill or directly apply terminal
  behavior. Accepted placement freezes internal/root/exchange identity,
  product, side, and original intended size. Current REST-verified venue size,
  price, and revision are separate fields. A price-less externally created
  order begins with a nullable venue price derived from its actual observed
  limit-price field rather than a parent average or invalid zero. This is not
  accepted limit-price evidence, but it may remain authoritative for the
  narrow supported external-market case below.
- `ExecutionReconciler` brackets a fully paginated order-filtered List Fills
  read with two Get Order reads. A complete pass validates immutable identity,
  page/cursor integrity, exact fill count and size, VWAP, commission, terminal
  hold release, supported sizing/trade type, and accepted-size bounds. Limit
  orders retain the positive accepted-price contract. A price-less market
  configuration is supported only when it is unambiguously base-sized,
  terminal, externally created, unchanged from durable size, and composed only
  of base-sized fills. Order type and nullable price participate in the stable
  aggregate signature. Unsupported quote sizing or nonterminal market evidence
  retries; internal ownership, changed market size, a durable positive market
  price, or quote-sized fill evidence quarantines and requests a global pause.
  Market venue terms cannot be revised.
- A changed Get Order configuration may advance current venue terms only for an
  externally created order with matching accepted edit-history evidence. The
  transition is idempotently appended to `order_venue_revision_audit`; original
  intent is unchanged. Internal, unverifiable, or post-effect revisions are
  contradictions.
- `fill_ledger` contains only authoritative REST entries and uses unique
  `exchange_entry_id` for idempotency. Reuse with changed immutable fields is a
  contradiction. Fill insertion and reconciliation-state advancement share one
  transaction; callbacks receive only committed rows. Every externally created
  order remains accounting-only even during a live pass, so it cannot originate
  Hotpoint automation. The overlapping account
  scan skips ledger-known `entry_id` values before requesting work, so replayed
  history cannot reopen already converged orders.
- The shared REST adapter serializes all read-only calls through one exclusive
  admission controller. Successful remaining/reset headers can proactively
  close admission at budget exhaustion; missing headers impose conservative
  inter-read spacing. HTTP 429 honors a bounded venue cooldown, admits one
  serialized recovery probe, and performs at most two retries. This policy
  never retries placement or cancellation mutations.
- A terminal summary is released only after two identical complete passes at
  least two seconds apart. Exact status, fill/cancel handling, zero-fill rearm,
  terminal follow-up, lot/event/fee consumers, and operator projection all wait
  for this boundary. Recovered fills remain accounting-only and never replay
  Hotpoint origination.
- Durable pending/retry/stabilizing/quarantine/effect state is selected at
  startup and by the due-work poller. Startup also selects local/exchange
  status contradictions and fails closed on missing accepted identity,
  unresolved rearm/effect work, or quarantine. The periodic drift auditor
  routes owned contradictions into the same exact path; it does not repair
  exchange-only orders.
- The immutable terminal decision key remains
  `(source placement client_order_id, FollowUpKind)`. Exact REST evidence adds
  price, size, fee, and fill-set facts without changing ownership or replay
  identity. Partial executions are factual accounting only; mid-order child
  allocation remains a non-goal.
- The cutover requires a fresh or operator-reset execution schema. Populated
  synthetic ledger/progress data is not migrated. The reconciliation-disable
  environment bypass is removed.

The resulting boundary adds consumer-owned
`ExecutionReconciliationPersistence` and `FillLedgerReader` protocols, removes
the tracker/reconciler/post-fill compatibility modules, and leaves one exact
behavior path. The executable dependency baseline is 10 reverse imports, zero
runtime cycles, 26 broad capabilities, and six reflection signatures.

##### 5.4C.5 Hotpoint persistence and cancellation boundary

Hotpoint is optional originating behavior, but any order it submits is real
exchange exposure. A port-only extraction would have retained three unsafe
facts: the accepted parent and execution identity committed independently,
failed or malformed restart reads looked identical to an empty history, and
the decay worker sent an internal `client_order_id` to the exchange cancel
endpoint. This stage corrects those faults as part of defining the port.

The implementation establishes these contracts:

- Required `HotpointPersistence` exposes only typed recent-placement history,
  typed open decay candidates, and atomic accepted-placement finalization.
  `main.py` supplies the same explicit-client
  `DatabaseOrderPersistenceAdapter` used by the other execution owners.
- After explicit Coinbase placement acceptance, one canonical database
  transaction inserts the auto-placed root and its immutable accepted
  execution identity. The root is its own flat strategy root, starts
  `PENDING`, has Hotpoint provenance enabled, and has replication disabled so
  it cannot cascade. Constraint or identity failure rolls back both writes.
- Exchange acceptance still precedes local commit. If local finalization
  fails, the rate-limit slot remains consumed, a global pause is requested,
  and the placement is never automatically resubmitted. A pause-notification
  failure cannot release the accepted slot.
- Startup history distinguishes successful empty hydration from unavailable or
  malformed evidence. Unsafe evidence disables Hotpoint origination for that
  process and prevents the decay worker from starting, while ordinary engine
  startup continues. Runtime and persisted rate-limit timestamps both use Unix
  epoch seconds; the detector's independent fill window remains monotonic.
- A decay candidate carries internal and exchange identities separately.
  Internal logs use `client_order_id`; Coinbase `cancel_orders` receives only
  the accepted exchange `order_id`. Missing exchange identity fails candidate
  hydration closed.
- `CancelRequestOutcome` classifies a per-order response as requested,
  rejected, or indeterminate. That result describes only request acceptance;
  authenticated observations and exact REST reconciliation remain terminal
  lifecycle truth. No cancel response mutates local terminal state.

The stage adds no schema, migration, deployment, operator transport, UI, CLI,
backup, recovered-fill replay, durable cancellation intent/outbox, detector
threshold/refire change, or global Hotpoint switch. The executable dependency
baseline is nine reverse imports, zero runtime cycles, 25 broad capabilities,
and six reflection signatures. At that checkpoint, Stage 5.5 remained
separately gated.

Validation completed on 2026-11-29: the complete local non-external gate passed
1,866 tests with 17 skipped and 11 external tests deselected. Changed-Python
compilation and `git diff --check` passed. Repository-graph build/check reported
430 files, 8,774 symbols, 1,523 indexed tests, and 200 semantic records with no
parse findings, fatal errors, or mismatches.

### 5.5 WebSocket factory

`core.execution_ports` defines required consumer-owned `WebSocketClient` and
`WebSocketClientFactory` contracts. `main.py` builds one credential-configured
`CoinbaseWebSocketClientFactory` and injects it into `OrderEngine`; the engine
no longer stores raw credentials or imports Coinbase/external transport code.

Every factory call creates a fresh wrapper and SDK client. Public clients set
SDK retry explicitly to `True`; private clients set it to `False` because the
engine owns the single private reconnect loop, generation transition, and
backoff. The engine retains its pre-stop gate, role-specific channels,
connect/subscribe/poll/disconnect sequence, and cleanup policy. The adapter
translates Coinbase close exceptions raised during open, subscription, or
polling to `WebSocketConnectionError` with the SDK exception preserved as the
cause; unrelated failures keep propagating under the established policies.
The 2026-12-01 hardening revision removes the SDK logger's own console handler
after client construction and leaves propagation enabled so each SDK record is
emitted once through application logging. The private owner now applies bounded
exponential backoff to consecutive pre-LIVE failures and requests a runtime
pause when its reconnect circuit opens; capped half-open attempts continue
until shutdown or a healthy LIVE generation resets the circuit.

This stage changes no feed sequencing, snapshot semantics, cumulative
observation or exact-execution behavior, schema, transaction, UI, operator
protocol, deployment, or public reconnect design. Public recovery still
depends on Coinbase SDK retry, `coinbase-advanced-py>=1.8,<2` remains the
accepted release range, and the wrapper's advanced raw-SDK escape remains
deferred. The resulting Stage 5.5 boundary was eight reverse imports, zero
runtime cycles, 23 broad capabilities, and six reflection signatures.

Public market-data Stage 6.2 later split that factory surface into public and
private builders, moved public connection ownership to
`PublicMarketDataComponent`, and extracted the shared mechanical connection
runner. The paragraph above remains the historical Stage 5.5 contract.

### 5.6 Compatibility and closeout

Status: implemented and validated 2026-11-29.

Move the `order.py` compatibility path behind the accepted facade without
creating a second implementation. Remove retired debt entries and reconcile
tests, living documentation, design status, and graph evidence.

Primary blast radius: `order.py`, legacy/manual consumers, boundary tests,
documentation, and generated/curated graph artifacts. The dashboard handler
boundary review was deferred to item 7; Stages 7.1-7.4 later completed the
authority separation without a cosmetic file split.

## Acceptance Criteria

- One transport-neutral command/query contract exists and is composed only by
  `main.py`.
- Every supported transport reaches the same application behavior; no parallel
  placement, cancellation, or strategy implementation is introduced.
- The supported ordinary placement contract creates a managed limit order; no
  facade command forwards arbitrary Coinbase order configuration. The legacy
  dashboard raw-placement migration is explicitly assigned and cannot remain a
  second supported behavior after transport extraction.
- `ConditionalExecutionWrapper`, its exclusive `conditional_orders` schema, and
  its parallel lifecycle surfaces are removed rather than ported. Future
  conditional execution extends the managed limit-order lifecycle.
- Lifecycle and persistence ordering remain with their existing authoritative
  owners.
- All originating facade commands use a race-free admission contract, with
  explicit tests for pause and shutdown interleavings.
- Query results cannot mutate authoritative runtime state.
- Internal identity uses `client_order_id`; exchange `order_id` appears only at
  exchange-facing boundaries.
- Hotpoint acceptance commits its root and exchange identity atomically;
  unsafe restart evidence disables only that optional feature, and decay
  cancellation never sends an internal ID to Coinbase.
- All 15 item-5 reverse imports are retired from `module_boundaries.toml`
  without weakening the equality-based debt contract.
- Required contract coverage and the complete `./scripts/run_tests.sh` gate pass.
- Living docs, this spec, and curated/generated repository-graph artifacts are
  reconciled with the implemented checkout.

## Resolved Decisions

1. **Ordinary placement path — approved 2026-11-26:** A plain application order
   is a managed limit order. Immediate reveal supplies conventional placement
   timing. Generic raw Coinbase placement is not part of the facade, and other
   exchange order types are deferred until their lifecycle is integrated.
2. **Dormant conditional execution — approved 2026-11-26:** Remove
   `ConditionalExecutionWrapper` and its exclusive persistence/configuration
   surfaces rather than porting an unused parallel lifecycle. Preserve active
   fill-ledger and profitability behavior. Any future conditional order is a
   managed limit-order strategy using the established lifecycle.

No material design decisions remain open. Discovery during an implementation
stage may return the spec to review rather than silently widening its scope.

## Implementation Mapping

Stages 5.1 through 5.3 are mapped as follows:

- `core/execution_core.py::ExecutionCore` owns the narrow transport-neutral
  shell. It exposes typed runtime status and transition results plus an
  enum-filtered detached stealth-order query. It has no database, exchange,
  dashboard, registry, or lifecycle-state-machine dependency.
- `core/stealth_order_manager.py::StealthOrderManager.snapshot_stealth_orders`
  owns deep detachment from the authoritative cache. It captures structural
  membership under the existing short cache lock and promises isolation from
  caller mutation, not cross-order transactional consistency.
- `bridges/stealth_order_bridge.py::StealthOrderBridge.get_stealth_orders`
  delegates to that one snapshot path and accepts `StealthOrderStatus`, not an
  untyped status string.
- `main.py::build_application_runtime` constructs one `ExecutionCore` from the
  shared bridge and `RuntimeController`, retains it in `ApplicationRuntime`,
  supplies the immutable exact execution-product set, and explicitly installs
  that same instance in the embedded dashboard.
- `tests/regression/test_execution_core_contract.py` verifies immutable admin
  results, rejection-as-data, enum filtering, nested detachment, internal
  client-ID indexing, serializable snapshot isolation, composition, all six
  command admission outcomes, drain accounting, and exception cleanup.

Stage 5.2 adds:

- `ExecutionCore` typed requests and explicit methods for single create, span,
  import, Rehide, manual reprice, and revealed-order move. Every method crosses
  the same `INFLIGHT_APPLICATION_COMMAND` registration exactly once.
- `dashboard_server.py` parses transport payloads into those request types and
  translates typed admission rejection back to `admission_rejected`. Its former
  check-then-act lifecycle precheck is removed.
- `StealthOrderBridge.move_revealed_stealth_order` is the explicit move
  mutation capability. Dashboard code no longer reaches through the bridge to
  invoke manager move methods.
- `StealthOrderBridge.rehide_stealth_order` retains readiness checks and the
  per-`client_order_id` action lock but no longer performs a nested admission
  registration. An already-admitted Rehide may therefore finish if pause wins
  while it waits for that lock.
- Autonomous reveal, anchor-repricing, and Hotpoint admission guards are
  unchanged; they remain separate worker-originated operations.
- Import retains its documented partial-result behavior but the validated
  batch occupies one application admission registration. The previously found
  import/export omission of `enable_hotpoint_replication` is deliberately not
  changed in this stage and remains assigned to operator-protocol cleanup.

No lifecycle state machine, database schema, exchange adapter, worker admission
guard, or item-5 reverse-import debt entry changes in stage 5.2.

Stage 5.3 adds:

- `core/execution_ports.py` defines consumer-owned structural protocols for the
  execution projection sink and WebSocket, fill, placement, and stealth
  lifecycle hook capabilities. Stateless no-op implementations support
  deliberately isolated construction without service-locator fallback.
- `main.py::build_application_runtime` is the sole production lookup and
  composition point. It resolves the four existing registries once, shares the
  placement and lifecycle instances between manager and engine, and injects one
  `DashboardExecutionProjectionSink`.
- `OrderEngine` publishes orders, positions, engine status, logs, ticker, and
  spread through the injected sink. It registers its default fill logger before
  the existing event-stream subscriber, preserving callback order and registry
  failure semantics.
- `StealthOrderManager` dispatches placement and best-effort lifecycle audit
  callbacks through injected capabilities. Existing registry implementations
  and the event-stream subscriber remain unchanged.
- The dashboard adapter delegates to six narrow publisher methods; it creates no
  parallel state or serialization path. Calls remain synchronous and bounded
  because some engine call sites hold lifecycle or ticker locks.
- The executable boundary baseline removes exactly seven item-5 reverse imports
  and one broad constructor capability. The resulting frozen totals are 16
  reverse imports, zero runtime import cycles, 34 broad capabilities, and seven
  reflection signatures.

No persistence port, WebSocket factory, hook-registry redesign, audit-durability
change, callback scheduling change, or operator wire-contract change is part of
stage 5.3.

Validation: the complete local non-external gate passed 1,883 tests with 17
skipped and 11 external tests deselected. Repository-graph build/check passed
with 468 files, 7,590 symbols, 1,568 indexed tests, 183 semantic records, no
parse findings, no fatal errors, and no check mismatches.

Stage 5.2 validation: the complete local non-external gate passed 1,842 tests
with 17 skipped and 11 external tests deselected. Graph evidence is reconciled
in the stage closeout change.

Stage 5.3 validation: Python compilation and the executable source-only
boundary audit passed. The complete local non-external gate passed 1,895 tests
with 17 skipped and 11 external tests deselected. Repository-graph build/check
reported 461 files, 8,693 symbols, 1,542 indexed tests, and 186 semantic records
with no parse findings, fatal errors, or mismatches.

Stage 5.4A adds:

- The dormant `ConditionalExecutionWrapper` and wrapper-only
  `OrderInterceptionLayer` are removed. Their exclusive configuration flags,
  test demonstrations, and manual database inspection/setup tools are removed
  with them; no second conditional execution path remains.
- `database.order` no longer defines `conditional_orders` or its CRUD helpers,
  and `database.schema` now owns an 11-table canonical required set. This is an
  additive fresh-deployment contract change: no runtime migration or table
  drop is issued against an existing database.
- Managed stealth reveal conditions remain the single conditional strategy
  path. Active fill-ledger, lot construction, threshold processing, and
  profitability validation code and coverage remain in place.
- The retired module's broad capability and reverse import are removed from the
  equality-based boundary contract. The resulting frozen totals are 15 reverse
  imports, zero runtime import cycles, 33 broad capabilities, and seven
  reflection signatures.
- Stages 5.4B and 5.4C remained unimplemented and separately gated at this
  checkpoint; no active persistence owner or transaction/failure policy was
  moved in 5.4A.

Stage 5.4A validation: Python compilation, the executable boundary contract,
and `git diff --check` passed. The complete local non-external gate passed 1,891
tests with 17 skipped and 11 external tests deselected. Repository-graph
build/check reported 453 files, 8,641 symbols, 1,538 indexed tests, and 186
semantic records with no parse findings, fatal errors, or mismatches.

Stage 5.4B.1 adds:

- The fill repository consumes `FillLedgerPersistence` and contains no SQL or
  database import. Its formerly unreachable instrument-query body is restored
  as a real method used by `PositionLotBuilder`.
- `DatabaseOrderPersistenceAdapter` delegates to the retained fill helpers in
  `database.order`; each helper keeps its original per-call lock and transaction
  scope. The adapter requests strict insert errors so the repository preserves
  duplicate-success/error-failure semantics.
- `main.py` supplies the explicit adapter to `OrderEngine`; unsupported direct
  constructors and test fixtures must also provide the capability. The engine's
  fail-soft initialization policy is unchanged.
- The resulting frozen totals are 14 reverse imports, zero runtime import
  cycles, 32 broad capabilities, and seven reflection signatures. At this
  checkpoint, stages 5.4B.2-5.4B.4 and 5.4C remained separately gated.

Stage 5.4B.1 validation: Python compilation and `git diff --check` passed. The
complete local non-external gate passed 1,898 tests with 17 skipped and 11
external tests deselected. The executable boundary contract now freezes 14
reverse imports, zero cycles, 32 broad capabilities, and seven reflection
signatures. Repository-graph build/check reported 455 files, 8,668 symbols,
1,545 indexed tests, and 186 semantic records with no parse findings, fatal
errors, or mismatches.

Stage 5.4B.2 adds:

- The event publisher consumes `OrderEventStreamPersistence` and has no
  database import or module-shaped persistence capability.
- `DatabaseOrderPersistenceAdapter` retains the exact five-helper storage
  initialization order and delegates the event, lifecycle-history, snapshot,
  and latest-marker operations to canonical helpers with one explicit database
  client.
- Event IDs, idempotency keys, payload normalization, hook registration order,
  synchronous dispatch, and duplicate/error return behavior are unchanged.
  Lifecycle audit writes remain independent, best effort, and non-atomic.
- `main.py` supplies the same adapter for fill-ledger and event-stream
  persistence. The resulting frozen totals are 13 reverse imports, zero
  runtime import cycles, 31 broad capabilities, and seven reflection
  signatures. Stages 5.4B.3-5.4B.4 and 5.4C remain separately gated.

Stage 5.4B.2 validation: Python compilation and the executable boundary
contract passed. The complete local non-external gate passed 1,905 tests with
17 skipped and 11 external tests deselected. Repository-graph build/check
reported 456 files, 8,697 symbols, 1,552 indexed tests, and 186 semantic
records with no parse findings, fatal errors, or mismatches.

Stage 5.4B.3 adds:

- The bridge consumes `SpanParentOrderReader` and contains no database import.
- The existing adapter delegates the parent-row lookup to the canonical helper
  with its explicit database client; no SQL or transaction boundary moves.
- Existing-row verification remains inside all deterministic rung locks.
  Missing rows and lookup failures remain fail-closed preflight failures, and
  no new rung is written after either condition.
- `main.py` supplies the same adapter for span reads, fill-ledger persistence,
  and event-stream persistence. The resulting frozen totals are 12 reverse
  imports, zero runtime import cycles, 31 broad capabilities, and seven
  reflection signatures. Stage 5.4B.4 and 5.4C remain separately gated.

Stage 5.4B.3 validation: Python compilation, `git diff --check`, and the
executable boundary contract passed. The complete local non-external gate
passed 1,910 tests with 17 skipped and 11 external tests deselected.
Repository-graph build/check reported 457 files, 8,712 symbols, 1,556 indexed
tests, and 186 semantic records with no parse findings, fatal errors, or
mismatches.

Stage 5.4B.4 adds:

- `MoveManager` consumes required `CancelledOrderMovePersistence` and contains
  no database import.
- `OrderEngine` uses one private construction path for manual and automatic
  cancelled-parent moves, and `main.py` supplies the same concrete adapter as
  the other execution persistence ports.
- The adapter delegates all move operations to canonical helpers with one
  explicit database client. Existing SQL, lock, transaction, return, and
  fail-soft behavior remains in those helpers.
- The unreachable duplicated pending-execution tail is removed without
  changing the reachable workflow. The frozen totals are 11 reverse imports,
  zero runtime import cycles, 31 broad capabilities, and seven reflection
  signatures. Stage 5.4C remains separately gated.

Subsequent cancelled-parent follow-ups retain this boundary while adding one
exact-row atomic automatic finalizer and one atomic manual root-plus-audit
creator. The manual capability replaces the former independent parent and audit
capabilities. It now also accepts a move-specific command UUID and normalized
request fingerprint and returns a typed commit outcome. The original parent row
serializes manual and automatic completion, exact command retries replay the
committed IDs, and changed reuse conflicts. Completed history remains plural;
no generic application-command ledger or operator method is introduced.

Stage 5.4B.4 validation: Python syntax parsing, `git diff --check`, and the
executable boundary contract passed. The complete local non-external gate
passed 1,913 tests with 17 skipped and 11 external tests deselected.
Repository-graph build/check reported 458 files, 8,737 symbols, 1,559 indexed
tests, and 188 semantic records with no parse findings, fatal errors, or
mismatches.

Stage 5.5 adds:

- required WebSocket client/factory protocols owned by the execution consumer;
- one credential-configured concrete Coinbase factory at the composition root,
  with a fresh wrapper and SDK client for each public/private worker;
- explicit SDK retry ownership (`True` public, `False` private) without moving
  the engine's private reconnect generation, backoff, or cleanup lifecycle;
- adapter translation of Coinbase closed-connection exceptions into the
  existing project exception while retaining exception causality; and
- complete removal of raw WebSocket credentials and exchange imports from
  `OrderEngine`, retiring the last item-5 reverse edge and two broad constructor
  capabilities.

Stage 5.5 validation: the complete local non-external gate passed 1,873 tests
with 17 skipped and 11 external tests deselected. Changed-Python compilation,
`git diff --check`, and the executable boundary contract passed at eight reverse
imports, zero runtime cycles, 23 broad capabilities, and six reflection
signatures. Repository-graph build/check reported 431 files, 8,798 symbols,
1,530 indexed tests, and 201 semantic records with no parse findings, fatal
errors, or mismatches.

Stage 5.6 adds:

- direct `main.py` composition of the retained `order.py` compatibility API
  with the same `ExecutionCore` instance used by the dashboard;
- typed `CreateStealthOrderSpanRequest` delegation and explicit rejection
  handling, so direct Python span origination crosses the shared atomic
  application-command admission boundary exactly once;
- one narrow detached product-metadata reader for optional price camouflage,
  replacing the adapter's reach-through to `bridge.stealth_manager`;
- removal of the dashboard's hidden compatibility-registration side effect
  while retaining its handler bridge for the later item-7 review;
- preservation of legacy request translation, span normalization, deprecation
  warnings, success/error response shaping, and fail-soft camouflage; and
- removal of two obsolete `genai_tools` diagnostics that either attempted live
  creation without composing a runtime or regex-inspected source already
  covered by regression tests.

The empty item-5 debt group remains in the executable contract as a regression
sentinel. No lifecycle owner, database/schema/transaction boundary, exchange
behavior, operator protocol, UI, deployment path, or item-6/item-7 ownership is
changed. At this Stage 5.6 checkpoint, the frozen boundary remained eight
reverse imports, zero runtime cycles, 23 broad capabilities, and six reflection
signatures.

Stage 5.6 validation: the complete local non-external gate passed 1,881 tests
with 17 skipped and 11 external tests deselected. Changed-Python compilation
and `git diff --check` passed. Repository-graph build/check reported 429 files,
8,812 symbols, 1,536 indexed tests, and 201 semantic records with no parse
findings, fatal errors, or mismatches.

## Stage 7.1 - Truthful Operator Read Projections

Stage 7.1 is implemented as the first approved operator-boundary slice:

- `main.py` composes one `OperatorProjectionStore` from the shared
  `ExecutionCore`, startup-selected runtime product catalog, and market-metrics
  tracker. The dashboard projection sink receives that instance explicitly.
- The store owns only bounded direct-order, position, engine-status, and log
  presentation state. It never retains stealth orders or market metrics as a
  second authority.
- `StealthOrderManager.snapshot_stealth_order_projection()` first detaches and
  JSON-normalizes its cache, then performs one bulk canonical-root read through
  injected `StealthParentPersistence`. It holds no manager cache lock during
  database I/O and returns the usable manager snapshot if enrichment fails.
- `StealthOrderBridge` and `ExecutionCore` expose that detached read capability.
  Bootstrap, list, export, catch-up, requested, runtime, and periodic
  publications all use the same path. Bootstrap performs one stealth read and
  reuses it in both response locations.
- Operator products come from the live-or-fallback catalog already selected by
  startup; request handling no longer rereads `products.json`.
- The 30-second loop remains only a safety publication cadence. It does not
  hydrate or own state.

Wire shapes, response ordering, the bootstrap notification barrier, bounded
fanout, and all mutation behavior remain unchanged. The retained HTML pages
are feature inventory for the planned redesign, not architectural authority.
In particular, this stage does not endorse or preserve generic parent CRUD.

At the Stage 7.1 checkpoint, typed command migration, removal of generic parent
update behavior, and instance-owned WebSocket transport remained separate
Stages 7.2 and 7.3. Stage 7.2 now completes the command migration described
below; transport instance ownership remains Stage 7.3.

## Stage 7.2 - Typed Operator Mutations and Atomic Maintenance

Stage 7.2 is implemented as the approved operator-command boundary:

- `dashboard_server.py` retains JSON-RPC parsing, response shaping, and
  publication requests, but every mutation and runtime lifecycle action calls
  one explicit typed `ExecutionCore` method. The transport receives no
  orderbook, bridge, manager, persistence, or `RuntimeController` capability.
- The six existing originating methods remain under the atomic
  `application_command` guard and require `RUNNING`.
- Price-condition, original-root target, and original-root replacement-limit
  edits use `application_maintenance`. The state decision and in-flight
  registration share the runtime state lock; only `RUNNING` and `PAUSED` are
  accepted. A shutdown either drains an already-registered edit or rejects an
  edit that did not start.
- Managed cancel and guarded settled-state cleanup use
  `application_wind_down`. They retain wind-down availability through
  `DRAINING`, reject after `STOPPED`, and continue to treat exchange
  cancellation acceptance as pending rather than terminal truth.
- Runtime status, pause, resume, and shutdown also route through
  `ExecutionCore`. `RuntimeController` owns the non-daemon drain thread and the
  synchronous fallback if worker startup fails.
- Root strategy definitions remain owned by the original root. Target and
  replacement-limit edits affect future planning only: they do not rewrite
  committed children or fills, and changing the maximum never changes
  `current_order_replacement`. Price-condition edits continue to materialize
  the root condition onto eligible hidden/pending children under deterministic
  per-order action locks.
- Generic `v1.strategy.update_parent` is removed as a clean protocol break with
  no alias. Its only retained feature becomes the narrow
  `v1.strategy.update_replacement_limit` contract; size, limit-price, status,
  and replacement-counter CRUD are not exposed.
- Persistence remains on the existing manager-owned ports and concrete
  explicit-client adapter. Root-only SQL predicates prevent child strategy
  writes, and persistence succeeds before the manager cache changes.
- Guarded cleanup cancels active local strategies first and deletes only after
  both local and durable unresolved-exposure checks pass. There is no global
  kill switch and no database migration or existing-data rewrite.
- At this stage, the then-retained manager prototype received only the minimum
  wire adaptation for the new replacement-limit method. UI redesign,
  authentication, CLI, TypeScript/build-chain work, deployment changes, and
  WebSocket session/fanout ownership remained outside Stage 7.2. The later
  Operator Console Stage 6B retired that prototype.

The known pre-reveal cancel/parent-projection hazard is not hidden inside this
boundary change; it remains a separately tracked cancellation issue. Stage 7.2
retires both item-7 persistence import debts and deletes the obsolete dashboard
CRUD repository. At that checkpoint, checklist item 7 remained open for Stage
7.3 transport instance ownership and Stage 7.4 closeout.

Validation evidence: the complete local non-external gate passed 1,949 tests
with 17 skipped and 11 external tests deselected. The cancellation publication,
pipeline, and recovery stress regressions passed inside that gate.

## Stage 7.3 - Instance-Owned Operator Transport

Stage 7.3 implements the approved operator transport ownership boundary:

- `main.py` constructs one explicit `OperatorWebSocketTransport` from the shared
  `ExecutionCore`, `OperatorProjectionStore`, host, port, and state-publication
  interval. No module dependency installer or mutable transport singleton
  remains.
- The instance owns its listener, event loop, retained daemon thread,
  connected/bootstrap-pending clients, client-presence event, bounded state and
  latest-per-product ticker coordination, spread window, active-request
  barrier, and periodic publication tasks.
- `start()` returns only after the listener binds. Bind failure is raised to
  `main.py` and aborts startup instead of leaving the engine alive without its
  operator endpoint.
- `main.py` starts the listener after passive stealth hydration and before
  startup reconciliation. It deliberately does not register the transport as
  a runtime stop hook: cancel and guarded cleanup ingress remains available
  through `DRAINING`.
- The composition root completes or joins `RuntimeController.drain_and_stop()`
  first, then stops the transport. Shutdown gives already-active RPCs a bounded
  opportunity to emit their one terminal response before the listener closes,
  cancels remaining publication tasks, clears instance state, and joins the
  retained thread.
- `DashboardExecutionProjectionSink` wraps a narrow six-method publication
  protocol. `OrderEngine` and `PublicMarketDataComponent` therefore cannot
  receive command dispatch, socket/session, or transport lifecycle capability.
- Protocol framing, method schemas, bootstrap ordering, payloads, database and
  exchange behavior, deployment, UI, authentication, and admission semantics
  are unchanged. The executable dependency-debt sets do not widen.

Regression coverage binds and tears down a real ephemeral listener, proves bind
failure is synchronous, proves two transport instances do not share projection
or fanout state, proves active RPC response-before-close behavior, and proves
the composition root stops the transport only after runtime `STOPPED`.

Stage 7.3 validation: the complete local non-external gate passed 1,952 tests
with 17 skipped and 11 external tests deselected. Changed-source compilation,
schema parsing, diff validation, living documentation, and repository-graph
evidence are reconciled in the same change.

## Stage 7.4 - Item-7 Boundary Closeout

Stage 7.4 closes checklist item 7 without changing runtime behavior:

- A focused review confirmed that `main.py` is the only production constructor
  of `OperatorWebSocketTransport`; stress harnesses and tests construct isolated
  non-production instances.
- All 18 operator methods remain equal across `OperatorRpcMethod`, the
  executable schema, and the immutable dispatch map. Mutations and lifecycle
  controls cross typed `ExecutionCore` methods; operator reads use the
  owner-backed `OperatorProjectionStore`.
- The existing architectural regression now freezes the transport's exact
  constructor capabilities and the projection wrapper's single publisher
  capability. Known bridge, manager, persistence, orderbook, REST-client, and
  runtime-controller reach-through names remain forbidden.
- The executable module contract retains an empty item-7 import-debt group and
  no runtime import cycle. Physical extraction of JSON-RPC handlers would add
  file churn without moving application authority and is not part of the
  boundary.
- Repository-graph startup ordering now names
  `OperatorWebSocketTransport.start` rather than the removed module helper.

The unused position projection is deferred to the future operator-console
review because neither retained client consumes it. Local-only pre-reveal
cancellation parent-projection drift remains a separate lifecycle fault;
authentication remains console/deployment work; and durable operator/audit
events remain checklist item 9.

Stage 7.4 validation: the complete local non-external gate passed 1,952 tests
with 17 skipped and 11 external tests deselected. Changed-Python compilation,
diff validation, living documentation, and repository-graph build/check are
reconciled in the same change. Checklist item 7 is complete.

## Product-Routing Admission Amendment

The separately approved market-data routing review established that a public
ticker source can differ from the exact exchange instrument. The UI catalog is
not an adequate security or correctness boundary because import and future CLI
callers also reach `ExecutionCore`. Its constructor therefore requires the
immutable configured execution-product set. Single creation and every imported
root validate `request.product_id` inside the existing originating admission;
span creation validates the span product before delegation. Public source
aliases and otherwise unconfigured symbols fail before manager persistence or
exchange work. This adds no second placement path, changes no child behavior,
and preserves one `application_command` registration per originating command.

Regression and complete-gate coverage for the shared routing amendment pass as
part of the public market-data closeout: 1,236 regression tests pass with 17
skipped, and 2,049 non-external tests pass with 17 skipped and 11 external tests
deselected. Repository-graph build/check is reconciled at 373 files, 8,896
symbols, 1,658 indexed tests, and 208 semantic records.

Relevant current navigation:

- `genai_data/MODULE_DEPENDENCIES.md`
- `module_boundaries.toml`
- `core/execution_core.py::ExecutionCore`
- `operator_projection.py::OperatorProjectionStore`
- `main.py::build_application_runtime`
- `core/runtime_controller.py::RuntimeController.track_admitted_inflight`
- `core/stealth_order_manager.py::StealthOrderManager.create_stealth_order`
- `bridges/stealth_order_bridge.py::StealthOrderBridge`
- `core/order_engine.py::OrderEngine`
- `core/execution_ports.py::WebSocketClientBuilder`
- `external/coinbase_websocket.py::CoinbaseWebSocketClientFactory`
- `external/websocket_connection.py::run_websocket_connection`
- `business/public_market_data.py::PublicMarketDataComponent`
- `order.py::create_stealth_order_span`
- `order.py::create_limit_order_span`
- `business/move_manager.py::MoveManager`
- `dashboard_server.py::OperatorWebSocketTransport.handle_client_message`
