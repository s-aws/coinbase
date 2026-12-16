# Partial Executions and Exact Fill Authority

Reconciled on 2026-12-01.

## Current strategy contract

The Python partial-fill follow-up strategy is retired. Partial executions are
recorded as factual exchange fills, but they do not allocate replacement
capacity or originate child orders. A future mid-order allocation strategy is
a separately reviewed feature, not an extension of this accounting path.

## Observation and fill authority

Authenticated Advanced Trade WebSocket order rows are provisional cumulative
observations. They are persisted in `order_observation_audit` and merged as
monotonic high-watermarks in `order_execution_state`; they are never decomposed
into individual fills. Terminal WebSocket status is evidence that exact work is
due, not an end-of-stream or strategy-effect barrier. Snapshot rows follow the
same rule. A row with `leaves_quantity` resolves its current accepted total as
leaves plus cumulative filled size; a size or limit-price disagreement with the
stored venue terms queues exact REST work without overwriting either original
strategy intent or the last verified venue terms.

`business/execution_reconciliation.py::ExecutionReconciler` owns the single
exact path. For one accepted placement it:

1. reads Get Order;
2. fully pages List Fills by exchange `order_id`;
3. reads Get Order again and rejects an aggregate that changed during paging;
4. verifies immutable order identity, typed current order configuration, fill
   count, exact size, weighted price, commissions, hold state, accepted-size
   bounds, and supported fill shape; terminal externally created base-sized
   market orders are the sole nullable accepted-price exception;
5. atomically inserts previously unseen exact entries and advances durable
   reconciliation state; and
6. releases terminal effects only after two identical complete passes at least
   two seconds apart.

`fill_ledger.exchange_entry_id` is the exact fill idempotency key.
`exchange_trade_id`, exchange `order_id`, timestamps, liquidity, and raw payload
are evidence, not internal order identity. Reusing an entry ID with different
immutable data, receiving an unsupported trade type or quote-sized fill,
finding an internally owned market configuration, or discovering changed exact
evidence after an applied effect quarantines the placement and requests a
runtime pause. Quote-sized or nonterminal market configurations remain
incomplete durable retry work.

Original strategy size and price remain in `order_parent`, and original
accepted size remains in `order_execution_state.intended_size`. Current
Coinbase-accepted size/price live in the separate venue-term fields. A changed
configuration is accepted only for an `externally_created` order and only when
Get Order contains matching accepted `edit_history` evidence. That transition
is written once to `order_venue_revision_audit`. An internal-order edit,
missing/mismatched edit history, or a revision after terminal effects is a
contradiction and quarantines the placement.

The only internal-edit recovery is an explicit operator-reviewed price-only
workflow. It does not accept an open edit, size/side/product/identity change,
pre-existing local fill, operator stop, pending rearm, or previously applied
effect. While exactly `PAUSED`, review brackets fully paginated fills with Get
Order, requires accepted edit history and an exact settled full fill, and
returns a frozen evidence digest. Confirmation repeats that proof and commits
the audit plus `PENDING`/`NONE` reset atomically. The normal two-stable-pass
reconciler then imports fills and applies the terminal effect with Hotpoint
automation disabled; the runtime remains paused throughout.

## Consumer barrier and recovery

Exact fill rows are committed before accounting consumers run. Lot building,
the fill event stream, and fee accounting consume only those committed rows.
Live exact fills for internally owned orders may also trigger an opted-in
Hotpoint action. Externally created fills and startup-recovered fills are always
accounting-only and cannot originate or replay that automation.

Filled, cancelled, failed, expired, pending-rearm, and nonterminal corrected
status effects are projected from a converged authoritative summary. A
cancelled zero-fill placement can rearm only through that boundary. A cancelled
placement with exact fills follows cancellation/fill safety policy instead of
being treated as zero-fill. Ordinary terminal follow-up identity remains the
immutable `(source placement client_order_id, FollowUpKind)` contract; exact
REST evidence supplies its price, size, fees, and fill-set digest without
changing that identity.

Startup compares exchange-open state, selects every unresolved owned execution
row, and blocks decision activation until exact work converges and pending
effects are applied. Missing accepted execution identity for an exchange-open
owned order, quarantine, unresolved rearm/effect state, or exhausted immediate
convergence fails closed. A background due-work scan and the periodic drift
auditor recover later gaps, including local/exchange status contradictions.
There is no reconciliation-disable environment flag.
Resume also fails closed while execution-reconciliation storage is unavailable
or any quarantined/recovering row remains unresolved.

## Schema cutover

Stage 5.4C.4 deliberately supports a fresh or operator-reset execution schema.
The former synthetic `derived_trade_key`, `partial_fill_progress`, and
`order_match_audit` model is not migrated because those rows were cumulative
observation deltas rather than exact executions. Canonical runtime schema now
uses:

- `fill_ledger` for immutable REST fill entries;
- `order_execution_state` for accepted identity, provisional high-watermarks,
  original intent, current accepted venue terms, retries, stable-pass evidence,
  quarantine, and effect acknowledgement;
- `order_venue_revision_audit` for append-only REST-verified external-order
  revisions plus the tagged reviewed internal price-only exception; and
- `order_observation_audit` for immutable provisional exchange evidence.

## Future partial-fill strategy

A replacement strategy requires an approved design covering durable allocation
claims, exact quantity conservation across multiple fills, minimum size and
increment rules, idempotent child origination, root strategy authority,
operator stop/cancellation behavior, restart recovery, and complete failure
coverage. It must consume this exact ledger rather than recreate a WebSocket
delta pipeline.

Internal order lineage continues to use `client_order_id`; exchange order,
trade, and entry IDs remain exchange evidence. See `ORDER_ID_HANDLING.md`,
`DATA_MODELS.md`, and `design_specs/EXECUTION_CORE.md`.
