# Design Spec: Durable Stealth Lifecycle Delivery

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Durable lifecycle direction, quarantine recovery, and Stage 9.2A implementation approved on 2026-11-30 |
| Checklist or objective | Modular-monolith checklist item 9 |
| Last evidence review | 2026-11-30 placement, lifecycle producer, persistence, recovery, retention, deployment, and dependency review based on `072a8d03` |
| Active implementation | Stage 9.2A durable placement-attempt prerequisite only |

## Problem

Stealth lifecycle audit delivery is synchronous and fail-soft. Its sole
subscriber performs several independent projection writes, so a process or
database failure can retain canonical stealth state without the corresponding
audit transition. A later transactional outbox cannot repair an earlier
placement ownership gap: the current reveal and move paths record a failed
placement-parent preinsert but can still call Coinbase.

If Coinbase accepts such a request, the runtime can have a live exchange order
without durable local ownership or a restart-recoverable attempt identity.
Attaching `REVEAL_SUCCEEDED` to a later outbox transaction would therefore
overstate the guarantee.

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

## Deferred Stages

Stage 9.2B adds the lifecycle outbox and immutable transition contract. Stage
9.2C cuts over all lifecycle producers together and removes the synchronous
lifecycle registry. Stage 9.2D adds bounded leased delivery, retry/quarantine,
idempotent projections, and operator health. Stage 9.3 reconciles retention and
operations, and Stage 9.4 reassesses whether any process split is justified.

None of those deferred stages is authorized by the Stage 9.2A approval.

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

Stage 9.2B and every later outbox or lifecycle-delivery stage remain unapproved
and unimplemented.
