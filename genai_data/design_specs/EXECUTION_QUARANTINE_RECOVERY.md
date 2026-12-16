# Design Spec: Reviewed Execution-Quarantine Recovery

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Accepted 2026-12-16 |
| Objective | Recover one exact internally owned price-edit/full-fill contradiction without bypassing canonical reconciliation |
| Implementation | Typed review/resolve boundary, atomic persistence transition, operator UI, regression coverage, living docs, and repository graph |

> Current behavior is established by code and tests. This spec records the
> narrow recovery boundary; it does not authorize generic unquarantine, live
> database repair, runtime resume, or exchange mutation.

## Problem

An internally owned revealed order was accidentally edited directly at
Coinbase. The price changed while product, side, and size remained the same,
and the order later filled completely. Exact reconciliation correctly treated
the changed venue terms as a contradiction: local strategy intent still held
the original price, so importing terminal fills without proving the edit could
misattribute execution or apply a follow-up from untrusted terms.

The resulting execution row was durably quarantined and the runtime paused.
The Private feed card showed `Desynced` and described reconnecting because the
snapshot reconciliation barrier could not complete, even though connectivity
was not the operative blocker. There was no safe operator workflow between
leaving the row quarantined and performing an unsupported direct SQL repair.

## Accepted Decision

Add one operator-reviewed exception for this exact contradiction class:

- internally owned limit order;
- unchanged `client_order_id`, exchange `order_id`, root, product, side, and
  accepted base size;
- one changed positive accepted limit price corroborated by Coinbase accepted
  edit history;
- untouched local `OPEN` parent and managed `REVEALED` owner;
- exact active placement identity, zero local authoritative fills, no pending
  rearm/operator stop, no filled terminal decision, and no applied effect; and
- Coinbase reports the complete size `FILLED`, settled, with a fully paginated
  exact fill set.

Everything else remains quarantined. In particular, there is no recovery for
an open edit, size/side/product change, missing edit evidence, partial or
unsettled execution, changed local ownership, or previously applied effect.

## Review and Confirmation Flow

1. Runtime status reads bounded recovery context from PostgreSQL without a
   Coinbase call. Any unresolved row blocks Resume.
2. `v1.audit.execution_quarantine.review` requires exactly `PAUSED` and one
   internal `client_order_id`.
3. The existing exact-reconciliation reader performs Get Order, fully
   paginated List Fills, then Get Order again. The two aggregate signatures and
   accepted edit evidence must remain identical.
4. The service validates the local context and exact terminal result, then
   hashes material local identity, the stable Coinbase order aggregate,
   accepted venue-edit evidence, and the exact fill-set digest.
5. The console displays original/revised price, size, terminal status,
   settlement, fill count, weighted price, commission, edit time, and the
   frozen `review_digest`. Review itself writes nothing.
6. `v1.audit.execution_quarantine.resolve` requires explicit confirmation and
   re-runs the complete review. Any digest change rejects without mutation.
7. One transaction locks and revalidates parent, execution state, managed
   stealth owner, fill ledger, venue-revision history, and terminal decision.
   It appends the reviewed revision audit and changes only current venue terms,
   revision, sync/effect state, retry/stability fields, and effect timestamp.
8. The existing reconciler is requested with `allow_automation=False`. Its
   ordinary two-stable-pass path imports fills and applies the canonical
   terminal effect. Hotpoint fill automation is disabled, but configured
   terminal processing may still create the normal hidden follow-up. The
   runtime remains paused, so that follow-up cannot place until explicit
   Resume.

## Durable Evidence and Idempotency

The existing `order_venue_revision_audit` table remains the sole revision
ledger. No schema or repair table is added. For this path:

- `evidence_digest` is the operator `review_digest`;
- `raw_revision_json.source` is
  `OPERATOR_REVIEWED_INTERNAL_PRICE_EDIT`;
- the evidence envelope includes review and venue digests, review time, raw
  accepted edit object, exact terminal summary, and fill-set digest; and
- the unique revision/audit constraints plus digest lookup make exact replay
  return `changed=false` rather than append another revision.

The original `order_parent` strategy price and
`order_execution_state.intended_size` never change. Only the current accepted
venue price and monotonic revision advance.

## Admission and Concurrency

Review and resolve cross a dedicated `execution_recovery` in-flight category.
`RuntimeController.track_paused_maintenance_inflight` admits that category only
in `PAUSED`; Resume refuses while one is active. `ExecutionCore.resume_runtime`
also fails closed when durable recovery health is unavailable or its blocking
count is nonzero.

`ExecutionRecoveryBinding` is a bind-once adapter used only to close the
composition cycle: the operator transport needs `ExecutionCore` before the
`OrderEngine` can receive its projection sink. After engine construction the
binding delegates to the engine-owned reconciler. It does not implement a
parallel recovery path.

## Operator Presentation

Runtime/bootstrap/dashboard projections include `execution_reconciliation`
with storage availability, blocking count, and at most 50 exact rows. The
console:

- renders the precise quarantine reason and internal `client_order_id`;
- labels Private health `Blocked` when durable recovery is unresolved instead
  of calling the condition a reconnect;
- disables Resume until all rows converge and effects apply;
- permits evidence review only for rows the server marks reviewable; and
- never optimistically removes or rewrites projected order state.

## Ownership and Invariants

| Concern | Owner and invariant |
|---|---|
| Remote evidence | `ExecutionReconciler`; same complete read/parse path as normal exact reconciliation |
| Runtime command boundary | `ExecutionCore`; review/resolve are PAUSED-only and Resume is fail-closed |
| Lifecycle concurrency | `RuntimeController`; recovery is tracked and cannot race Resume |
| Durable transition | `database.order`; all local preconditions and revision write share one transaction |
| Internal identity | `client_order_id`; exchange `order_id` is corroborating Coinbase identity only |
| Terminal effects | Existing `OrderEngine` fill and follow-up path; no recovery-specific effect implementation |
| Operator wire/UI | Versioned schema, explicit handlers, generated TypeScript contracts, reviewed console workflow |

## Scope

- Typed enums, review/context/resolution models, and persistence ports.
- Read-only recovery health plus review and resolve application methods.
- Existing-table atomic revision transition and replay.
- Operator JSON-RPC schema, handlers, generated types, and console workflow.
- Private health correction and Resume interlock.
- Unit, database, protocol, UI, and full regression coverage.
- Living documentation and repository-graph evidence.

## Non-Goals

- No generic unquarantine or arbitrary evidence override.
- No direct SQL repair workflow.
- No support for open, partial, unsettled, size, side, or product edits.
- No Coinbase placement, cancellation, or edit from the recovery command.
- No automatic runtime Resume.
- No new database table, customer/tenant model, or multi-operator approval.
- No Hotpoint replay or alternate fill/follow-up implementation.
- No deployment, live database mutation, or repair of a named production row
  as part of implementation.

## Alternatives Rejected

- **Restore only from Git:** source rollback cannot reconcile an already
  changed and filled exchange order.
- **Force local price with SQL:** lacks fresh Coinbase proof, transactionally
  bypasses invariants, and leaves no typed operator audit.
- **Generic unquarantine button:** turns every contradiction class into an
  unreviewed execution-authority path.
- **Trust the terminal WebSocket row:** cumulative private-feed observations
  are not exact fill-ledger authority.
- **Import fills immediately after one read:** loses bracket stability, digest
  confirmation, and the existing two-pass effect barrier.
- **Resume after confirmation:** can admit a follow-up placement before exact
  fills and terminal effects converge.

## Acceptance Evidence

- Review is non-mutating and regression coverage rejects unsupported remote or
  local changes.
- Resolve regression coverage rejects digest drift and proves rollback on
  locked local drift.
- The database integration proof writes one tagged audit and resets only the exact
  quarantine; exact replay is idempotent.
- Reconciliation is queued with automation disabled and Resume remains blocked
  until the recovery row reaches `CONVERGED`/`APPLIED`.
- Protocol and console render exact evidence and the corrected `Blocked`
  Private status.
- The complete non-external suite passes 2,276 tests with 11 external tests
  deselected. Protocol generation, lint, strict type checking, all 126 console
  tests, production build, two-asset verification, graph rebuild/check, and
  clean diff checks pass.
