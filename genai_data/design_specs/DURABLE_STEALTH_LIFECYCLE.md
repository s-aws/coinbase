# Design Spec: Durable Stealth Lifecycle Delivery

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Durable lifecycle direction, quarantine recovery, Stages 9.2A, 9.2B, 9.2D, 9.2C, and 9.3A implementation, the Stage 9.4 no-split decision approved on 2026-11-30, and the Stage 10.4 post-commit wake optimization approved on 2026-12-02 |
| Checklist or objective | Modular-monolith checklist item 9 |
| Last evidence review | 2026-12-02 clean five-repetition post-commit wake comparison with exact durable-fallback and projection checks |
| Completed implementation | Stages 9.2A placement recovery, 9.2B transition/outbox foundation, 9.2D delivery, 9.2C atomic producer cutover, 9.3A cleanup-safe projection retention, and the Stage 10.4 in-process wake optimization |

## Problem

Before Stage 9.2C, stealth lifecycle audit delivery was synchronous and
fail-soft. Its sole subscriber performed several independent projection
writes, so a process or database failure could retain canonical stealth state
without the corresponding audit transition. Stage 9.2A repaired the earlier
placement-ownership gap by
requiring durable admission before every stealth REST placement, but it did not
make lifecycle audit transitions durable.

## Accepted Direction

The project will keep one process and use PostgreSQL transactional-outbox
delivery rather than introducing a broker or networked service. Delivery will
be at least once with idempotent projections and per-logical-
`client_order_id` ordering. Other placement, fill, and WebSocket hooks remain
best effort in the first boundary.

Before that cutover, Stage 9.2A establishes durable placement-attempt evidence.
Every stealth REST placement must first commit its placement parent and one
immutable prepared attempt. A failure at that boundary pauses the runtime and
prevents the REST request. A crash after preparation is always treated as a
possibly sent request; recovery never blindly resubmits it.

Stage 9.2B establishes only the transition vocabulary and persistence shape
needed by that later cutover. It deliberately leaves every runtime producer,
hook, projection, and delivery path unchanged so an unused table cannot create
a partial durability claim.

Stage 9.2D activates the delivery side without activating any producer. The
runtime can lease, project, retry, quarantine, inspect, and exactly requeue an
outbox row, while the existing synchronous hook remains the only producer path
until the separately approved Stage 9.2C atomic cutover.

Stage 9.2C cuts every lifecycle producer over together. Each producer owns one
transaction that locks and validates canonical state, applies the complete
state mutation, and inserts one or more immutable lifecycle transitions before
publishing the result in memory. The synchronous registry and legacy lifecycle
writers are removed in the same change so no transition has two producer paths.

## Stage 9.2C Producer Contract

- `CREATED` begins the logical lifecycle only after successful activation. The
  provisional fail-closed creation row remains pre-lifecycle containment.
- `CONDITION_WATCHING`, `CONDITION_RESET`, and `CONDITION_MET` commit with the
  corresponding `PENDING`, `HIDDEN`, or `TRIGGERED` canonical state. A restart
  preserves committed `TRIGGERED`, durably resets interrupted `PENDING` holds,
  and durably contains invalid active-order data as `ERROR`.
- Every prepared Coinbase REST placement attempt commits one
  `REVEAL_ATTEMPTED` row with its placement parent and attempt journal before
  the request. Live acceptance, direct move acceptance, and startup recovery
  commit `REVEAL_SUCCEEDED` through the accepted-placement transaction.
- A final rejected or indeterminate placement commits `REVEAL_FAILED` with the
  terminal attempt and canonical `ERROR` state. Intermediate post-only
  rejection remains placement-journal evidence and can proceed to a fresh
  prepared attempt.
- `PLACEMENT_BLOCKED` is a stateful diagnostic occurrence, not a polling log.
  A producer locks the canonical row and emits only when its normalized reason
  differs from the current canonical failure reason. Acceptance clears that
  reason in the accepted-placement transaction.
- `FILL_RECEIVED` represents a positive reconciled cumulative-execution
  advance, not receipt of an exchange message. When the same update also
  produces `EXECUTED` or `CANCELLED`, the fill occurrence is inserted first
  and both rows share the canonical transaction.
- Local intentional cancellation is the logical `CANCELLED` boundary because
  automation stops immediately even while exchange withdrawal is unresolved.
  Later exchange confirmation does not duplicate the logical transition; a
  racing fill may still advance the order to `EXECUTED`.
- Non-placement containment transitions use `ERROR`, including conflicting
  late-fill identity and invalid hydrated active-order data.
- Every transition carries a complete event-time state snapshot required by
  projection. Delayed delivery must not substitute later mutable canonical
  values for omitted event evidence.
- Canonical `revealed_orders` history remains a JSON array of objects across
  every later lifecycle commit. Immutable runtime mappings are normalized to
  ordinary JSON objects at the shared database-serialization boundary; they
  are never persisted through a string fallback. Startup and lazy hydration
  reject a non-object history entry, leaving hydration incomplete rather than
  silently omitting accepted-placement ownership.
- Event identities are created once before a retry loop and reused exactly.
  Canonical rows are locked and expected status is verified before mutation;
  per-logical-order outbox order remains the delivery order.
- Lifecycle identities remain internal `client_order_id` values. The original
  flat root remains `root_client_order_id`; a placement `client_order_id` and
  Coinbase `order_id` are optional occurrence evidence and never replace
  logical ownership.

## Stage 9.2C Failure and Recovery Semantics

- A failed pre-REST canonical/outbox transaction rolls back placement parent,
  attempt, and transition evidence together, pauses through the established
  path, and makes no Coinbase request.
- Accepted exchange evidence is never downgraded or resubmitted because a
  later local commit is ambiguous. The runtime pauses and the existing
  placement-attempt recovery resolves the same placement identity.
- A failed local/unconfirmed canonical producer transaction publishes no
  in-memory success. Confirmed exchange acceptance is the safety exception: the
  runtime pauses but retains the known-live placement in its in-memory index
  and state so incoming exchange evidence remains attributable. The durable
  attempt journal and restart recovery remain authoritative, and the placement
  is never resubmitted.
- Projection failure occurs after canonical commit and cannot roll trading
  state back. Existing delivery retry, quarantine, exact requeue, and lane
  isolation semantics remain unchanged.
- The separate reveal-history relation remains secondary analysis evidence.
  Durable lifecycle context carries the placement facts required to audit the
  transition even if a secondary reveal-history write fails.

## Stage 9.2C Non-Goals

- No historical backfill, delivered-row retention or purge policy, general
  audit repair command, broker, process split, UI/API/CLI protocol change,
  deployment operation, reset execution, or Coinbase behavior change.
- Stage 9.2C does not make secondary reveal-history rows authoritative and does
  not change root/child lineage, pricing mathematics, exchange request fields,
  or exact-fill authority.

## Stage 9.2A Contract

- `stealth_placement_attempts` is the single journal for ordinary reveal,
  post-only retry, and move-revealed placement attempts.
- The internal attempt and ownership keys are `client_order_id` values.
  Coinbase `order_id` is stored only after exchange evidence provides it.
- One database transaction validates the flat root, creates or validates the
  placement `order_parent`, and inserts the prepared attempt before REST.
- Each post-only retry receives its own placement `client_order_id` and attempt
  row. The next attempt cannot begin before the preceding rejected outcome is
  durable.
- Accepted, rejected, indeterminate, and locally aborted outcomes are durable.
  First final evidence is immutable; a replay must match it.
- Prepared and indeterminate attempts are unresolved. Startup inspects them
  before stealth hydration or strategy activation.
- Recovery exhausts the authenticated List Orders pagination boundary and
  requires one exact matching `client_order_id`, non-empty exchange
  `order_id`, product, side, size, and submitted price. Incomplete pagination,
  absence, duplicates, malformed evidence, or identity conflicts quarantine
  the attempt and fail startup closed.
- Matching exchange evidence may finalize acceptance and its execution
  identity. Recovery cannot infer rejection from absence and cannot resubmit.
- The journal has no cascade foreign key. Guarded cleanup retains it; only the
  full operator reset erases it.

## Stage 9.2A Failure Semantics

- Preparation failure means no Coinbase placement request is made.
- Outcome persistence failure pauses the runtime. The prepared row remains the
  durable recovery key, and the live process retries the exact finalization
  without submitting again.
- A crash before the network request can leave a prepared row. Treating that
  row as possibly sent sacrifices liveness but prevents duplicate exchange
  orders.
- Recovery evidence is exchange-facing and therefore uses `order_id` only at
  that boundary. All local joins, journal keys, and flat-root checks use
  `client_order_id`.
- Coinbase response-shape changes fail closed. No heuristic product, price,
  size, or status coercion may manufacture acceptance.

## Stage 9.2B Contract

- `StealthLifecycleTransition` is a frozen, versioned, enum-backed envelope.
  It carries a stable UUID event identity, logical and flat-root
  `client_order_id` values, explicit `status_from` and `status_to`, UTC
  occurrence time, detached context, optional placement `client_order_id`, and
  optional Coinbase `order_id` evidence.
- Stage 9.2B introduced `stealth_lifecycle_outbox` as a required but inactive
  table. Unique
  `event_id` prevents duplicate identity, and identity-backed `outbox_id` plus
  `(client_order_id, outbox_id)` supports deterministic per-logical-order
  delivery order.
- The table has no foreign key to canonical order rows. Guarded stealth cleanup
  retains its evidence; only the full operator reset erases it.
- The sole insert primitive requires a caller-owned cursor. There is no public
  auto-committing append operation because a later producer must persist its
  canonical state mutation and transition row in the same transaction.
- The lifecycle event constraint included the existing `REVEAL_ATTEMPTED` enum
  value, but the Stage 9.2B checkpoint did not create a producer for it. Stage
  9.2C now produces it atomically with placement preparation.
- Stage 9.2B originally added no delivery metadata. Stage 9.2D extends that
  forward-compatible table in place; it does not change the Stage 9.2B
  producer transaction rule.

## Stage 9.2B Non-Goals and Failure Semantics

- At the Stage 9.2B checkpoint, no runtime path constructed or inserted a
  transition, so that foundation alone added no lifecycle durability and could
  not change order execution.
- At that checkpoint, synchronous fail-soft lifecycle hooks and their four
  independent projections remained the active audit path. Stage 9.2C later
  retired them.
- Duplicate event identity and invalid enum/status/context shapes fail at the
  model or database boundary; the internal insert participates in its caller's
  transaction and never commits independently.
- No UI, API, CLI, deployment launch, live-database mutation, historical
  backfill, producer repair, lifecycle mapping repair, or operator-health
  surface is part of this stage.

## Stage 9.2D Delivery Contract

- Contract version 2 added the generic `ERROR` lifecycle event. Version 1 rows
  remain readable, while `ERROR` is rejected unless its contract version is at
  least 2. At the Stage 9.2D checkpoint, `REVEAL_ATTEMPTED` still had no
  producer; Stage 9.2C supplies that producer under contract version 3.
- Delivery metadata is enum-backed: `PENDING`, `LEASED`, `RETRY`, `DELIVERED`,
  or `QUARANTINED`, with an attempt count, due time, bounded lease, last error,
  and delivery/quarantine timestamps. Owned delivery code changes those
  metadata fields; it does not rewrite the transition envelope.
- One in-process dispatcher claims due rows with PostgreSQL
  `FOR UPDATE SKIP LOCKED`. An earlier non-delivered row blocks later rows for
  the same logical `client_order_id`, including when the earlier row is
  quarantined. Other logical lanes may continue.
- One composition-owned coalescing signal wakes that same dispatcher after a
  canonical producer helper returns from a successful outbox-producing commit.
  It owns no queue or truth, notification failure cannot change the committed
  producer result, and the unchanged one-second durable poll remains the
  recovery path for a lost or absent hint.
- An expired lease is reclaimable. Each claim increments its attempt count.
  Projection failure rolls back every projection and acknowledgement, then
  releases the exact lease to bounded exponential retry or quarantine.
- Event stream, lifecycle history, eligible lifecycle snapshot, latest
  lifecycle marker, and outbox acknowledgement commit in one database
  transaction. Stable `event_id` uniqueness and outbox-order markers make a
  replay idempotent.
- Projection failure does not change canonical trading state and does not
  pause trading. It affects only delivery for the logical lane containing the
  failed event.
- Runtime health reports worker/storage state, counts by delivery status,
  oldest undelivered time, and bounded quarantine details. The exact
  `v1.audit.stealth_lifecycle.requeue` operator command requeues only the named
  quarantined `event_id`, resets its attempt budget, and wakes the worker.
- Guarded stealth cleanup locks the canonical order and outbox tables and
  refuses deletion while any outbox row is not `DELIVERED`. The non-cascading
  outbox remains retained; only the full operator reset erases it.
- Startup probes storage and starts delivery after placement-attempt recovery
  but before stealth bridge hydration. Probe failure fails startup closed.
  Shutdown is bounded; a lease left by an unresponsive database call expires
  and is reclaimable on a later startup.
- Deployment health requires the worker running, storage available, and zero
  quarantined rows. Delivery policy uses code-owned bounded defaults; Stage
  9.2D adds no configuration surface, broker, package, or process.

## Stage 9.2D Non-Goals

- At the Stage 9.2D checkpoint, no runtime lifecycle producer constructed or
  inserted an outbox row. Canonical state mutation plus outbox insertion
  remained the Stage 9.2C atomic-cutover requirement.
- At that checkpoint, synchronous fail-soft hooks and projections remained
  active. Stage 9.2C later removed them.
- No historical backfill, delivered-row purge/retention policy, general audit
  repair command, UI workflow, process split, or Coinbase behavior changes.

## Stage 9.3A: Cleanup-Safe Audit Retention

The operator approved the first narrow Stage 9.3 slice: ordinary guarded
cleanup preserves delivered lifecycle audit evidence while still removing
terminal operational stealth state.

- `stealth_order_lifecycle_history` and `stealth_order_snapshots` retain their
  logical `stealth_order_id`, unique event identity, and outbox identity but no
  longer carry a foreign key to the mutable canonical row. Canonical bootstrap
  removes both legacy cascade constraints idempotently.
- Existing delivery remains the only writer. It locks and verifies the
  canonical row before atomically projecting history, eligible snapshot,
  event-stream evidence, latest marker, and acknowledgement, so removing the
  redundant projection foreign keys does not weaken the production write path.
- Guarded cleanup retains its canonical/outbox table locks, global undelivered
  evidence guard, and unresolved-exposure guard. A successful cleanup retains
  the outbox, lifecycle history, snapshots, event stream, placement attempts,
  and stealth-move evidence.
- The read-only lifecycle audit resolves retained logical owners from flat
  `order_parent.execution_owner_client_order_id` evidence as well as live
  stealth rows. It classifies a missing canonical row as archived only when the
  highest durable `outbox_id` for that owner has an enum-backed terminal status;
  a missing nonterminal owner remains an error.
- Secondary `stealth_order_reveal_history` remains a mutable best-effort
  projection and retains its canonical cascade. Making that data independently
  durable or queryable is not part of Stage 9.3A.

Delivered-row purge, permanent event-identity deduplication, historical
backfill, a general repair command, new UI/API/CLI audit workflows, and process
splitting remain separately gated. The separately approved Stage 9.4
reassessment retains the current in-process dispatcher and names it only as the
first future extraction candidate; see
`PROCESS_BOUNDARY_REASSESSMENT.md`. That decision changes no producer,
retention, or operator behavior. The later Stage 10.4 wake hint improves the
retained in-process path and does not satisfy any process-extraction trigger.

## Stage 10.4 Wake-Hint Evidence

The clean five-repetition isolated-database report at `3a570745` retained the
production-default one-second poll and reduced the identical already-idle
append-to-claim p95 from 1,010.755 ms to 1.380 ms. Every repetition observed
one empty pre-append claim and one post-commit hint, exact append/claim/delivery
and projection counts, no quarantine, zero exchange calls, and zero net thread
or file-descriptor growth. The report SHA-256 is
`80948ebb0459058a07e73282dc28dd134112b04bb3c09dad96ff8763aadbfd60`.
This proves the bounded reference-host remedy, not a production SLO or a new
delivery authority.

## Acceptance Evidence

Stage 9.2A tests prove atomic parent/attempt admission, no REST call after
admission failure, exact outcome replay, post-only attempt serialization,
restart acceptance recovery, fail-closed contradictory or incomplete evidence,
retention through guarded cleanup, schema/bootstrap/reset coverage, startup
ordering, and unchanged flat hierarchy. On 2026-11-30 the complete local
non-external gate passed 2,100 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation, `git diff --check`, living-document
reconciliation, and repository-graph build/check also pass. The graph records
376 files, 9,040 symbols, 1,693 indexed tests, and 213 semantic records with no
parse findings, fatal errors, history-snapshot errors, or check mismatches.

Stage 9.2B tests prove enum and identifier validation, UTC normalization,
detached immutable-envelope context, caller-owned cursor serialization, absence
of a public auto-commit append path, exact required schema, unique event
identity, per-client ordering index, absence of cascading foreign keys,
duplicate rollback, guarded-cleanup retention, and unchanged dependency debt.
On 2026-11-30 the complete local non-external gate passed 2,115 tests with 17
skipped and 11 external tests deselected. Changed-Python compilation,
`git diff --check`, living-document reconciliation, and repository-graph
build/check also pass. The graph records 377 files, 9,062 symbols, 1,699
indexed tests, and 215 semantic records with no parse findings, fatal errors,
history-snapshot errors, or check mismatches.

Stage 9.2D tests prove version compatibility, bounded owned-worker lifecycle,
startup storage probing and ordering, lease recovery, per-logical-order lane
ordering, atomic idempotent projections and acknowledgement, retry and
quarantine isolation, exact requeue, global pending-outbox cleanup protection,
operator protocol/health projection, and deployment-health requirements. On
2026-11-30 the complete local non-external gate passed 2,127 tests with 17
skipped and 11 external tests deselected. Changed-Python compilation, JSON
validation, `git diff --check`, and graph build/check pass. The graph records
379 files, 9,210 symbols, 1,707 indexed tests, and 220 semantic records with
no parse findings, fatal errors, history-snapshot errors, or check mismatches.

Stage 9.2C tests prove canonical-state/outbox rollback, ordered multi-event
execution transitions, placement-block deduplication, event-time projection,
pre-REST attempt evidence, classified placement finalization, hydration reset
and containment, local cancellation, terminal-child creation, and synchronous
producer retirement. On 2026-11-30 the complete local non-external gate passed
2,118 tests with 17 skipped and 11 external tests deselected. Changed-Python
compilation, tool-manifest JSON validation, and `git diff --check` pass. The
graph records 377 files, 9,182 symbols, 1,700 indexed tests, and 220 semantic
records with no parse findings, fatal errors, history-snapshot errors, or check
mismatches.

Stage 9.3A tests prove idempotent removal of both legacy projection cascade
constraints, retained lifecycle history/snapshots/event-stream/outbox evidence
after guarded cleanup, continued secondary reveal-history cleanup, archived
terminal audit discovery through flat execution ownership, and fail-closed
missing nonterminal ownership. On 2026-11-30 the complete local non-external
gate passed 2,121 tests with 17 skipped and 11 external tests deselected.
Changed-Python compilation, tool-manifest JSON validation, `git diff --check`,
and repository-graph build/check also pass. The graph records 377 files, 9,190
symbols, 1,703 indexed tests, and 220 semantic records with no parse findings,
fatal errors, history-snapshot errors, or check mismatches.

The 2026-11-30 reveal-history correction proves accepted object-valued history,
including nested timestamps, remains object-valued after a later canonical
terminal execution commit. Startup and lazy hydration reject scalar history
entries without constructing placement ownership. The complete local
non-external gate passes 2,127 tests with 17 skipped and 11 external tests
deselected; changed-Python compilation, `git diff --check`, and repository-
graph build/check also pass. The graph records 378 files, 9,243 symbols, 1,708
indexed tests, and 222 semantic records with no parse findings, fatal errors,
history-snapshot errors, or mismatches.
