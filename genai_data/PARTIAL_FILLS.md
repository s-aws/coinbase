# Partial-Fill Strategy Status

Reconciled on 2026-11-28.

## Current strategy contract

The Python partial-fill follow-up strategy is retired. It was incomplete and
must not be treated as an available execution policy. There is no public
`allow_partial_fills` configuration, carry allocator, minimum-size claim,
partial-fill child factory, or partial-fill-specific lifecycle event.

This retirement does **not** discard exchange observations. Every observed
cumulative-quantity advance still passes through `business/order_progress.py`
and `OrderEngine._process_ws_order_delta`, which currently preserve:

- cumulative-quantity delta calculation and limited replay suppression;
- synthetic `WS_DERIVED` fill-ledger insertion;
- order-match audit evidence; and
- terminal cleanup of the in-memory progress record.

The existing `partial_fill_progress` table and database helper names are
temporarily retained as compatibility names for observation watermarks. New
table creation contains only order/progress fields; strategy allocation fields
are not part of the current schema. These names may be replaced only as part of
the separately reviewed durable execution-progress redesign.

These retained mechanics are compatibility behavior, not a correct execution
truth model. They must not be described as individual Coinbase fills.

## WebSocket and REST authority boundary

The Advanced Trade user WebSocket reports cumulative order projections, not
distinct fill records. Its messages are not a guaranteed event log. The
operator has observed a terminal order update with zero remaining quantity
arrive before a later order update carrying changed cumulative fields. A
subscription snapshot is a state-convergence mechanism for missed updates; it
is not historical fill replay. Historically a snapshot could include recently
terminal orders, but recovery must work whether Coinbase includes them or
returns open orders only.

The approved boundary for the next authoritative-progress design is therefore:

- a WebSocket order update is a provisional execution observation;
- a cumulative increase is progress, not proof of one individual fill;
- terminal lifecycle state is independent of execution-detail completeness;
- later cumulative observations remain admissible after terminal status;
- snapshots may converge aggregate order state but cannot reconstruct missed
  individual executions; and
- Advanced Trade REST historical fills are authoritative for execution
  identity, exact size, price, fees, and time.

Coinbase FIX is unavailable to this operator and is explicitly outside the
project's migration and recovery design.

## Known implementation faults

The problem is broader than missing durable decomposition fields:

- `OrderProgressTracker` labels a cumulative observation delta as a new match
  and uses the order's cumulative average price as that synthetic row's price.
  Multiple fills between observations cannot be decomposed, and a changed
  cumulative average is not the exact price of the latest fill.
- `OrderEngine` finalizes and removes the progress watermark on the first
  terminal update. A later cumulative update can therefore initialize a new
  zero-based watermark and attribute previously observed quantity again.
- `FillReconciler` assumes a one-to-one pairing between synthetic WebSocket
  rows and REST fills. It flags REST-only fills for operator investigation
  instead of importing them, so it cannot repair the delivery gaps for which
  reconciliation is needed.
- The compatibility watermark does not persist `last_filled_value`,
  `last_total_fees`, or `snapshot_seq`. Restart can replay value/fee deltas and
  restart audit sequence numbering.
- In-memory progress advances before several independent best-effort writes.
  A failed write followed by an identical same-process observation can remain
  suppressed and unpersisted.

Persisting more fields, making the existing writes atomic, or moving the same
logic behind a port would make an invalid fill decomposition more durable. The
next implementation must first replace the observation/fill model. Ordinary
terminal follow-up origination already has a durable source-decision contract
keyed by `(source placement client_order_id, FollowUpKind)`; authoritative
progress must integrate with, not bypass or reinterpret, that terminal
contract.

Stage 5.4C.4 remains separately gated. This approved authority boundary does
not authorize schema, runtime, reconciliation, follow-up timing, or migration
changes. Its focused plan must define the REST import/retry barrier, durable
observation merge rules, terminal-late-update handling, existing-table
transition, and which price-sensitive consumers must wait for authoritative
fills.

## Future partial-fill strategy

A replacement is a new feature, not a repair of the retired implementation. It
requires an approved design covering at least:

- exchange-fill identity and cumulative observation ordering;
- durable allocation/claim state with crash recovery;
- exact quantity conservation across one or more fills;
- idempotent child origination and terminal replay behavior;
- minimum size, increment, and notional handling;
- root strategy ownership versus child execution ownership;
- operator stop, cancellation, and reconciliation semantics; and
- complete regression and restart/failure coverage.

Internal order lineage continues to use `client_order_id`; `order_id` remains
an exchange-API identifier only. See `ORDER_ID_HANDLING.md`, `DATA_MODELS.md`,
and the execution-core design specification for the surrounding contracts.
The implemented terminal boundary is specified separately in
`design_specs/TERMINAL_FOLLOW_UP_ORIGINATION.md`.
