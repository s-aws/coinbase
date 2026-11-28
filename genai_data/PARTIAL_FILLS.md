# Partial-Fill Strategy Status

Reconciled on 2026-11-28.

## Current contract

The Python partial-fill follow-up strategy is retired. It was incomplete and
must not be treated as an available execution policy. There is no public
`allow_partial_fills` configuration, carry allocator, minimum-size claim,
partial-fill child factory, or partial-fill-specific lifecycle event.

This retirement does **not** discard factual exchange evidence. Every
cumulative fill advance still passes through `business/order_progress.py` and
`OrderEngine._process_ws_order_delta`, which preserve:

- cumulative-quantity delta calculation and replay suppression;
- fill-ledger insertion;
- order-match audit evidence; and
- terminal cleanup of the in-memory progress record.

The existing `partial_fill_progress` table and database helper names are
temporarily retained as compatibility names for factual watermarks. New table
creation contains only factual order/progress fields; strategy allocation
fields are not part of the current schema. These names may be replaced only as
part of the separately reviewed durable execution-progress redesign.

## Known limitation

The compatibility watermark does not yet persist every in-memory decomposition
field (`last_filled_value`, `last_total_fees`, and `snapshot_seq`). A restart
during a nonterminal execution can therefore lose enough context to make exact
post-restart delta reconstruction unsafe. Do not repair this by restoring the
retired strategy. Ordinary full-terminal follow-up origination now has a
durable source-decision contract keyed by `(source placement client_order_id,
FollowUpKind)`, but that does not make nonterminal progress restart-safe. The
next approved work must redesign factual execution progress and integrate with,
not bypass, that terminal contract.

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
