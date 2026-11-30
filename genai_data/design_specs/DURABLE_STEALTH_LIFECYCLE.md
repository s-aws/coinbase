# Design Spec: Durable Stealth Lifecycle Delivery

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Durable lifecycle direction, quarantine recovery, Stage 9.2A, and inactive Stage 9.2B implementation approved on 2026-11-30 |
| Checklist or objective | Modular-monolith checklist item 9 |
| Last evidence review | 2026-11-30 lifecycle producer, transaction, projection, retention, deployment, test, documentation, and dependency review based on `28fd7c64` |
| Active implementation | None; Stages 9.2A and 9.2B are complete, and every operational cutover stage is deferred |

## Problem

Stealth lifecycle audit delivery is synchronous and fail-soft. Its sole
subscriber performs several independent projection writes, so a process or
database failure can retain canonical stealth state without the corresponding
audit transition. Stage 9.2A repaired the earlier placement-ownership gap by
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
- `stealth_lifecycle_outbox` is a required but inactive table. Unique
  `event_id` prevents duplicate identity, and identity-backed `outbox_id` plus
  `(client_order_id, outbox_id)` supports deterministic per-logical-order
  delivery order.
- The table has no foreign key to canonical order rows. Guarded stealth cleanup
  retains its evidence; only the full operator reset erases it.
- The sole insert primitive requires a caller-owned cursor. There is no public
  auto-committing append operation because a later producer must persist its
  canonical state mutation and transition row in the same transaction.
- The lifecycle event constraint includes the existing
  `REVEAL_ATTEMPTED` enum value, but Stage 9.2B does not create a producer for
  that currently unproduced event.
- The table has no delivery status, lease, attempt, retry, quarantine, or
  acknowledgement fields. Those belong to the separately reviewed dispatcher
  stage rather than an inactive storage contract.

## Stage 9.2B Non-Goals and Failure Semantics

- No runtime path constructs or inserts a transition, so Stage 9.2B alone adds
  no lifecycle durability and cannot change order execution.
- Existing synchronous fail-soft lifecycle hooks and their four independent
  projections remain the active audit path.
- Duplicate event identity and invalid enum/status/context shapes fail at the
  model or database boundary; the internal insert participates in its caller's
  transaction and never commits independently.
- No UI, API, CLI, deployment launch, live-database mutation, historical
  backfill, producer repair, lifecycle mapping repair, or operator-health
  surface is part of this stage.

## Deferred Stages

Stage 9.2C will cut over all lifecycle producers together and remove the
synchronous lifecycle registry. It cannot ship without Stage 9.2D bounded
leased delivery, retry/quarantine, idempotent projections, operator health, and
the minimum guard that prevents cleanup from orphaning pending outbox rows.
Stage 9.3 reconciles the remaining retention and operations surface, and Stage
9.4 reassesses whether any process split is justified.

None of those deferred stages is authorized by the Stage 9.2B approval.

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

Every operational producer or delivery stage remains separately gated and
unimplemented.
