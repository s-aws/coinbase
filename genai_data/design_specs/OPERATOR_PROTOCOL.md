# Design Spec: Operator JSON-RPC Protocol

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Stage 1, Stage 2A, outbound bootstrap notification barrier, and Stage 7.2 clean command-contract break approved through 2026-11-29; product-routing projection amendment approved 2026-11-30 |
| Checklist or objective | Normalize the operator transport and complete its bidirectional schema before TypeScript generation |
| Last evidence review | 2026-12-01, Stage 6B unified-console consumer cutover; no wire change |
| Implementation | Stage 1 framing, Stage 2A bidirectional contracts and producer validation, response-first bootstrap notification gating/catch-up, Stage 7.1 truthful reads, Stage 7.2 typed mutations, product-routing projection amendment, and sole-console consumer mapping implemented |

## Decision

Use strict JSON-RPC 2.0 over the existing plain WebSocket listener. Application
methods have explicit `v1.*` names. Every client request supplies a canonical
lowercase UUID, object params, and receives exactly one correlated terminal
response. Server publications are named JSON-RPC notifications. Batch requests
and client notifications are unsupported.

The request UUID is correlation only. It does not grant replay safety or
generic idempotency. Domain keys such as deterministic `span_id` and caller
supplied create `client_order_id` retain their own contracts.

## Ownership

| Concern | Owner |
|---|---|
| Fixed methods, notifications, outcomes, reasons, and error codes | `core/enums.py` |
| Executable wire, method-param/result, and notification schema | `operator_api/schema.json` |
| Decode, inbound validation, method-correlated result validation, and framing | `operator_api/protocol.py` |
| Explicit application dispatch and projection publication | `dashboard_server.py` |
| Bounded operator state and fresh stealth/metrics reads | `operator_projection.py` |
| Atomic originating, maintenance, and wind-down command guards | `ExecutionCore` and `RuntimeController` |
| Lifecycle/persistence/exchange truth | Existing engine, manager, bridge, and persistence owners |
| Browser correlation and presentation | Unified TypeScript console, the sole supported browser client |

`operator_api` is transport-only. It must not acquire lifecycle, persistence,
exchange, or admission behavior. `dashboard_server.py` must not dispatch by
reflection or by transforming untrusted method strings into attribute access.

## Identifier Contract

- Wire and internal logical-order references use `client_order_id`.
- `order_id` appears only as exchange evidence or at exchange API boundaries.
- The JSON-RPC `id` is not an order ID.
- A new single-order create supplies its logical `client_order_id` in params.
- Span rung IDs remain deterministically derived from `span_id` by the existing
  planner.

## Session and Framing

`v1.session.bootstrap` is the initial client gate. It returns protocol
capabilities, runtime status, products, dashboard state, and the enriched
stealth-order projection. The bootstrap reads the already-hydrated manager
through `ExecutionCore` and reuses that one fresh view in both response
locations; products come from the startup-selected runtime execution catalog.
That catalog includes `default_spot_product_id`; public-only ticker aliases are
not order choices.
Registration places a socket behind a notification
barrier: no server notification is delivered until the validated bootstrap
response has been sent. The server then activates that socket and sends fresh
targeted runtime and stealth-order projections. Ticker and spread delivery
begins with later live updates and is not replayed. A failed bootstrap leaves
the socket barred. Direct correlated responses remain available, preserving
the deployment healthcheck's bootstrap-free `v1.runtime.status` query. Current
clients keep mutations unavailable until bootstrap succeeds.

Requests permit only `jsonrpc`, `id`, `method`, and `params`. Unknown versions,
methods, variants, top-level fields, or method params fail visibly. Parse and
invalid-request errors use `id=null` when no trustworthy correlation ID exists.

Success results contain one of:

- `succeeded`: the synchronous application operation completed;
- `accepted_pending`: durable intent or drain was accepted, but later truth is
  still pending; or
- `partial`: a documented non-atomic multi-entry operation partially
  completed.

The committed schema defines the exact top-level result for every method and
the params for every notification. After dispatch, the server selects the
result contract by the originating method, JSON-normalizes the handler payload,
and validates the wire value before success emission. RFC 3339 date-time
formats and stable nested product/status/parent fields are asserted; span and
cancel outcome discriminants reject combinations the producers cannot emit.
The method is not added to the response; clients retain it in their pending
request-ID map. A producer-contract defect returns one correlated
`INTERNAL_ERROR` with `indeterminate` evidence. Because a mutating handler may
already have completed, this failure never authorizes an automatic retry. The
adapter sends that error first, then independently attempts every runtime or
stealth-order projection requested by the completed handler. A projection
failure is logged, cannot replace or supplement the terminal response, and
does not suppress another requested projection.

Errors use standard JSON-RPC codes plus the reserved application range in
`OperatorRpcErrorCode`. `error.data.reason` is stable machine vocabulary;
field validation includes paths and operational failures retain stage,
identity, retryability, or retained-order evidence when available.

## Supported Surface

The authoritative method and notification inventories are the enums and
committed schema, checked against `dashboard_server._RPC_HANDLERS` by regression
tests. Params, results, and notifications are ordinary closed schema maps
consumed by the pinned deterministic TypeScript generator. The living
human-readable table is in `API_REFERENCE.md`.

The originating set remains exactly single create, span create, import,
Rehide, manual reprice, and move-revealed. Stage 7.2 moves every other retained
mutation through explicit typed `ExecutionCore` commands without redefining
that originating set. Price-condition, root-target, and root-replacement-limit
edits are post-bootstrap maintenance accepted in `RUNNING` or `PAUSED`;
managed cancel and guarded cleanup are wind-down work accepted until
`STOPPED`. Runtime status/control also crosses the facade.

The generic `v1.strategy.update_parent` method is retired without an alias.
`v1.strategy.update_replacement_limit` exposes only the original root's future
replacement ceiling; it cannot rewrite size, price, status, or the consumed
replacement counter. Root target edits likewise affect future planning, while
price-condition edits retain their existing eligible-child materialization.

Runtime, stealth-order, ticker, and spread publications are server
notifications and never command responses. Mutation handlers send the
correlated response before best-effort projection publication; a projection
publication failure does not rewrite a successful command result. The same
ordering applies when a completed handler's result violates its producer
contract: the correlated indeterminate error precedes the requested
best-effort projections.

Ticker and spread `product_id` is the exact execution product used by order
commands and UI lookup. Each payload also requires `source_product_id`, the
actual Coinbase public product that supplied the observation. Identity routes
repeat the same value in both fields; non-identity routes remain explicit and
never masquerade as venue-originated target quotes.

Span rung results retain the pre-existing `parent_order_id` spelling while
normal order projections expose `parent_client_order_id`. Stage 2A records that
as legacy wire debt instead of silently changing an existing result. Resolve it
as an explicit protocol migration before generated bindings become durable.

Method-result validation traverses the full response synchronously on the
WebSocket event loop. Current operator volume makes that acceptable; large
bootstrap/list/export payloads remain a documented scaling bound to remeasure
before high-volume or remote consumers are supported.

## Backup Versioning

Export document version 2 is lossless for the retained create contract,
including `enable_hotpoint_replication`. It exports active logical roots, not
derived follow-ups. Import version 2 requires the canonical
`coinbase.stealth-orders` schema marker.

Version 1 import is an explicit migration. Both an explicit `version: 1`
document and the historical unversioned
`export_active_stealth_orders_response` file are recognized. Its legacy
logical ID field maps to `client_order_id`, and
`enable_hotpoint_replication` defaults to `false` because the old format could
not preserve that choice. The result warns the operator.
Import is admitted once but remains per-entry/non-atomic and reports every
entry.

## Security and Recovery

JSON-RPC adds no authentication, authorization, TLS, origin check, or network
isolation. Supported deployment remains loopback-only. Secure remote or future
CLI access requires a separate threat model and authentication design.

A disconnected client does not queue commands for replay. A timeout is
indeterminate until a correlated response or authoritative projection proves
the outcome. Clients must not automatically retry a non-idempotent request
merely with a new JSON-RPC ID.

The bootstrap notification barrier provides response-first ordering, not a
lossless event-stream handoff. Notifications have no sequence cursor; market
updates before activation are intentionally not buffered or replayed.

## Scope and Non-Goals

In scope:

- protocol enums, complete bidirectional JSON Schema, strict framing, explicit
  dispatch, and method-correlated producer validation;
- the unified browser console and deployment healthcheck;
- removal of ghost wire variants;
- backup versioning, contract regression tests, docs, and graph evidence.

Not in scope:

- implementation details of the TypeScript/Vite toolchain and console, which
  are owned by `OPERATOR_CONSOLE.md`;
- static asset serving, which is likewise implemented under the console spec;
- operator authentication or remote exposure;
- new order types or strategy-economic changes;
- extraction of WebSocket session/fanout ownership from
  `dashboard_server.py`; or
- replay/deduplication for generic requests.

The later, separately approved Execution Core Stage 7.3 has since made that
session/fanout state instance-owned without changing this protocol contract,
its schemas, bootstrap ordering, or request/notification vocabulary.

## Acceptance Evidence

- Schema method inventory, protocol enums, and explicit dispatch are equal.
- Every method has a representative closed result contract; missing, extra,
  wrong-type, invalid-format, and impossible discriminated states fail before
  success emission; completed handlers still publish each requested projection
  after the correlated indeterminate error, with failures isolated.
- Notification inventory and method-specific payload contracts are complete,
  and current runtime, stealth, ticker, and spread builders conform.
- Malformed JSON, batch/non-object input, client notifications, unknown
  methods, legacy identifier names, and invalid params fail structurally.
- One request produces one response with the same UUID; notifications have no
  ID.
- Pending sockets receive no notifications; successful bootstrap sends its
  response before targeted catch-up and live fanout, while failure stays
  barred. Correlated runtime health reads remain available while pending.
- The unified console bootstraps, correlates requests, uses `client_order_id`,
  and contains no legacy `data.type`/ghost branches; the two standalone HTML
  consumers are absent after Stage 6B.
- Runtime deployment health uses `v1.runtime.status`.
- Every mutation and lifecycle control routes through `ExecutionCore`; strategy
  maintenance is atomically restricted to `RUNNING`/`PAUSED`, while cancel and
  cleanup retain wind-down admission through `DRAINING`.
- The generic parent CRUD method is absent from enum, schema, and dispatch; the
  replacement-limit method rejects extra CRUD fields.
- Backup v2 round-trips `enable_hotpoint_replication`; explicit v1 and
  historical unversioned migration contracts are tested.
- The product-routing closeout's complete non-external suite passes 2,049 tests
  with 17 skipped and 11 external tests deselected; the exact regression gate
  passes 1,236 tests with 17 skipped. Python compilation, schema parsing, diff
  validation, living documentation, and the 373-file/8,896-symbol/
  1,658-test/208-semantic-record repository graph are reconciled in the same
  change.
