# API Reference

Reconciled with the `prod` checkout on 2026-12-02. Current surfaces are the
Coinbase wrappers and the local dashboard WebSocket server. This checkout has
no enterprise HTTP Admin API, Spot sweep/campaign CLI, account-condition guard,
cancel/re-entry distance policy, or same-side hidden-order retreat subsystem.

## 1) Coinbase REST Wrapper (`CoinbaseRestClient`)

All wrapper-owned read methods use one adapter-instance admission controller.
Only one read may be in flight at a time. Successful SDK responses contribute
`x-ratelimit-remaining` and `x-ratelimit-reset` evidence; an exhausted budget
holds the next read until reset, and missing usable headers apply a 200 ms
minimum inter-read interval. HTTP 429 uses bounded `Retry-After` or reset
evidence (with bounded fallback delays), permits one post-cooldown recovery
read, and makes at most two retries. Placement and cancellation calls remain
outside this read retry policy.

### Account and portfolio
- `get_account_wallets()`
- `get_transaction_summary(product_type=None, contract_expiry_type=None, product_venue=None)`
- `get_accounts()`
- `get_portfolio(portfolio_id)`
- `list_portfolios()`

#### Transaction-summary fee schedules

`CoinbaseRestClient.get_transaction_summary(...)` wraps the authenticated
Advanced Trade endpoint:

```text
GET /api/v3/brokerage/transaction_summary
```

The wrapper accepts canonical enums and forwards their values using the SDK's
exact query names:

- `product_type`: `SPOT` or `FUTURE`
- `contract_expiry_type`: `EXPIRING` or `PERPETUAL`; applicable to futures
- `product_venue`: project enum currently exposes `CBE` and `FCM` (the
  Coinbase endpoint also documents `INTX`)

With no filters, the wrapper preserves the SDK's unfiltered call. Production
fee refreshes do not use that ambiguous aggregate. `FeeManager` makes two
independent filtered requests:

```text
SPOT   + CBE
FUTURE + EXPIRING + FCM
```

The response is a transaction-summary object, not the historical
`GET /api/v1/fees` shape. Relevant fields are:

- `total_fees`
- `fee_tier.pricing_tier`
- `fee_tier.maker_fee_rate`
- `fee_tier.taker_fee_rate`
- `fee_tier.aop_from` / `fee_tier.aop_to`
- `fee_tier.volume_types_and_range[]`
- `margin_rate` for futures responses
- `advanced_trade_only_volume` / `advanced_trade_only_fees`
- `coinbase_pro_volume` / `coinbase_pro_fees`
- `total_balance`
- `volume_breakdown[]`
- `has_cost_plus_commission`
- optional `has_promo_fee` when supplied by the SDK/API response

`FeeManager` caches one immutable snapshot per canonical product type, not one
snapshot per product id. A product id selects either the shared SPOT/CBE cache
or the shared FUTURE/EXPIRING/FCM cache. A valid explicit `product_type` hint
wins when a profitability caller has no canonical exchange product id; missing
or unknown ids without a valid hint resolve to the conservative SPOT cache.
Each filtered refresh is atomic: one request may succeed while the other
retains its own last-known-good/default snapshot. A futures response is rejected
unless `has_cost_plus_commission` is explicitly `true`.

Public inspection surfaces are
`get_fee_schedule_snapshot(product_id)`,
`get_profit_validation_fee_quote(product_id, post_only, product_type=None)`, and
`get_fee_info(product_id)`. A quote uses the maker rate only when
`post_only=True`; every other order uses the taker rate. Quote telemetry carries
the selected source, pricing tier, cost-plus flag, liquidity assumption,
exchange rate, and validation rate from the same immutable sample. Maker rates
are admitted when finite and may be signed; taker rates remain finite and
nonnegative. A signed maker rate is preserved as raw telemetry, while the
prospective validation base is floored at zero before product/regime cushions.
The model does not value an unrealized rebate, and fixed futures charges remain
mandatory.

These percentage schedules are separate from the CDE fixed per-contract cost.
The settlement-confirmed BIP/default fixed cost is `$0.12` per contract side;
the legacy full-size BTI/ETI/SLC/XRL value remains `$0.27` per contract side
pending independent reconciliation. This configuration change requires no
database correction or backfill. Use
`genai_tools.check_live_fee_tier` is the opt-in current-schedule diagnostic. It
requires explicit configured SPOT and FUTURE product contexts, discloses scope,
then performs one synchronous `FeeManager.refresh_now()` (exactly the two
filtered reads) and emits allowlisted response fields plus public snapshots,
maker/taker quotes, and the selected future's fixed cost. Any fallback schedule
is incomplete evidence. It never starts the periodic fee thread.

`genai_tools.lookup_order_fees` answers the separate historical question for
one explicit exchange `order_id` and expected product. It brackets complete,
bounded List Fills pagination with Get Order reads, asserts an optional expected
`client_order_id` without using it as an exchange lookup key, aggregates exact
size/price/commission evidence with `Decimal`, and fails nonzero on incomplete,
changed, or conflicting evidence. Production reconciliation accepts finite
signed REST commission only when the stable Get Order `total_fees` aggregate
matches the exact fill sum; negative commission is persisted as a realized
rebate. Its output excludes raw payload/account fields and deliberately omits
generic notional/basis-point calculations.

`get_account_wallets()` reads one SDK accounts page and filters deleted
accounts. It does not exhaust pagination in this checkout; do not treat its
wallet map as proof of complete account inventory.

### Product metadata
- `get_product(product_id)`
- `get_products(product_ids)`
- `get_product_dict(product_id)`

### Orders
- `get_open_orders()`
- `place_limit_order(product_id, side, limit_price, base_size|quote_size, client_order_id, post_only, time_in_force)`
- `create_order(...)` (pass-through/flexible order configuration)
- `list_orders(order_status=None, cursor=None)`
- `get_order(order_id)`
- `list_fills(order_id=None, product_id=None, start_date=None, end_date=None, cursor=None, limit=100)`
- `cancel_order(client_order_id)`
- `cancel_orders(order_ids)`
- `limit_order_gtc(...)`

### Fills and candles
- `list_fills(*, order_id=None, product_id=None, start_date=None, end_date=None, cursor=None, limit=100)`
- `get_candles(product_id, start, end, granularity="ONE_MINUTE")`

### Futures
- `get_futures_positions()`
- `list_futures_positions()`

### Notes
- `place_limit_order` delegates to GTC regardless of its legacy
  `time_in_force` argument, and returns the SDK response dictionary. Placement
  callers must classify acceptance with `classify_placement_response`.
- `list_fills` maps user-facing params to SDK keys (`order_ids`, `product_ids`, `start_sequence_timestamp`, `end_sequence_timestamp`).
  It also supplies `has_next` when Coinbase returns only a continuation
  `cursor`: a nonempty fills page with a cursor continues pagination; an
  empty page or missing cursor ends it. An explicit SDK `has_next` is retained.
  Callers must walk every page for complete account history. Production exact
  reconciliation admits finite signed `commission`; all price, size, count,
  hold, and completion fields keep their established positive/nonnegative
  rules.
- `list_orders` exposes the SDK continuation `cursor`; callers
  that require a complete exchange snapshot must walk every page and honor the
  response's `has_next`/`cursor` contract.
- `get_order(order_id)` performs an exact lookup by Coinbase's
  exchange-assigned `order_id`; internal correlation continues to use
  `client_order_id`.
- The legacy `cancel_order(client_order_id)` wrapper checks only whether the
  returned collection is nonempty. That boolean does not validate per-order
  success or prove exchange closure. Managed stealth cancellation uses the
  persisted intent and exact confirmation path described below.
- Raw `cancel_orders(order_ids=[...])` is exchange-ID oriented. The shared
  `classify_cancel_response` helper reports only whether the matching request
  was requested, rejected, or indeterminate; it never proves terminal order
  state. Hotpoint decay retains the internal ID for logs but passes only the
  accepted exchange ID to this endpoint.

## 2) Coinbase WebSocket Wrapper (`CoinbaseWebSocketClient`)

Connection lifecycle:
- `connect()`
- `disconnect()`
- `is_connected()`

Subscription and callbacks:
- `subscribe(products, channels, on_message=None, on_error=None)`
- `unsubscribe(products=None, channels=None)`
- `on_message(callback)`
- `on_error(callback)`
- `on_open(callback)`
- `on_close(callback)`

Utility:
- `sleep_with_exception_check(duration)`
- `get_sdk_client()`

Factory:
- `CoinbaseWebSocketClientFactory(api_key, api_secret)`
- `create_public(on_open=..., on_message=...)`
- `create_private(on_open=..., on_message=...)`

The wrapper accepts either Coinbase SDK `WSClient` or `WSUserClient`. `main.py`
constructs one credential-configured factory and injects its public builder
into `PublicMarketDataComponent` and its private builder into `OrderEngine`;
each builder call returns a fresh wrapper and SDK client without opening a
socket during composition. Public construction explicitly enables SDK retry.
Private construction disables SDK retry because the engine owns the private
generation/reconnect/backoff loop. Both owners receive
`external.websocket_connection.run_websocket_connection`, the policy-free
mechanical create/connect/subscribe/poll/disconnect path.

Each public replica also has a process-lifetime owner loop. If the mechanical
runner returns or raises after the SDK retry budget, that loop constructs a
fresh wrapper/client and retries with capped exponential backoff. The private
owner likewise treats every unexpected runner return as a reconnect boundary.
Each private generation remains non-LIVE until its complete snapshot is
persisted and the existing exact startup reconciliation succeeds.

Runtime connection ownership is split: the public component owns redundant
public clients and accepts only configured public role channels, while the
engine owns exactly one private client for user order data, futures balance
summary, and its heartbeat. Coinbase
closed-connection exceptions from open, subscribe, or poll are translated to
`WebSocketConnectionError` with their cause retained. The
instance-owned `UserFeedProcessor` retains authenticated envelopes, owns their
connection-generation sequence watermark, and reduces them through one ordered
queue; they do not use the public component's payload-hash dedup path.

Authenticated user order wire kinds are `snapshot`, `update`, and compatibility
`patch`; each row's `status` remains its independent lifecycle status. Initial
open orders are accumulated in pages of 50 until the first shorter page, then
drift-checked/hydrated without DB or order-lifecycle side effects. Only later
complete live rows enter bounded, keyed canonical `process_user_order`
dispatch; failed admission desynchronizes and reconnects.

## 3) Operator WebSocket JSON-RPC Contract

Transport is JSON-RPC 2.0 over a plain loopback WebSocket at
`127.0.0.1:<configured-port>`. The same listener serves the verified production
console build over ordinary HTTP; `/healthz` returns only its manifest proof.
Remote browsers use the setup-managed private Tailscale Serve HTTPS/WSS origin,
which terminates TLS and injects the authenticated Tailscale login before
proxying to loopback. The supported `python -m main` entrypoint owns the
embedded listener; `dashboard_server.py` is not a standalone runtime. Direct
non-loopback binding, Funnel, and a custom public proxy are unsupported; see
[CONFIGURATION.md](CONFIGURATION.md#dashboard-websocket-listener-dashboard_serverpy).

`main.py` composes one `OperatorWebSocketTransport`. That instance owns its
listener, event loop, retained thread, authenticated principals,
socket/bootstrap sets, bounded state and ticker fanout, per-principal request
windows, spread window, and periodic publication tasks. Browser HTTP requires
an allowed `Tailscale-User-Login`; browser WebSocket requires that identity and
an exact configured HTTPS `Origin`. A separate random local credential creates
a status-only internal-health principal. A listener bind failure aborts
startup. Operator ingress remains available through runtime
`DRAINING`; after the controller reaches `STOPPED`, the composition root gives
active requests a bounded response window, closes sockets and tasks, and joins
the transport thread. Execution and market-data components receive only the
narrow `DashboardExecutionProjectionSink`, not command/session/lifecycle
capabilities.

The executable protocol schema is committed at `operator_api/schema.json`.
`core.enums.OperatorRpcMethod`, `OperatorNotificationMethod`,
`OperatorOutcome`, `OperatorErrorReason`, and `OperatorRpcErrorCode` own
the fixed wire vocabulary. `dashboard_server._RPC_HANDLERS` is an explicit
method-to-function map; reflection or method-name dispatch is not supported.
The schema's `methodParams`, `methodResults`, and `notificationParams` maps are
the machine-consumable per-method contracts. The pinned
`json-schema-to-typescript` generator compiles those maps into the tracked
`operator_console/src/protocol/generated/operator-api.ts` declaration. The
generator checks deterministic double-generation and tracked-artifact drift;
the generated declaration is not a second protocol source.

### Request and response framing

Every client request has exactly this envelope:

```json
{
  "jsonrpc": "2.0",
  "id": "caller-generated-canonical-lowercase-uuid",
  "method": "v1.runtime.status",
  "params": {}
}
```

The server rejects batches, client notifications, non-object `params`,
unknown top-level fields, noncanonical IDs, unknown methods, and method-specific
schema violations. One request receives one correlated terminal success or
error response. The request ID is correlation only; it does not make a
non-idempotent operation safe to replay.

Success:

```json
{
  "jsonrpc": "2.0",
  "id": "same-request-uuid",
  "result": {"outcome": "succeeded"}
}
```

Application-success outcomes are `succeeded`, `accepted_pending`, and
`partial`. Acceptance never proves exchange-terminal truth. Errors use the
standard JSON-RPC `error.code` and `error.message` fields plus structured
`error.data`. Stable application reasons include `invalid_params`,
`engine_not_admitting`, `not_found`, `precondition_failed`, `conflict`,
`unavailable`, `operation_failed`, and `indeterminate`. Validation errors
include field paths; operational errors retain actionable evidence such as the
failed move stage and retryability.

After a handler returns, `operator_api.protocol` JSON-normalizes the payload,
resolves the exact result schema from the originating `OperatorRpcMethod`, and
validates that wire value before emitting success. The response remains
standard JSON-RPC and therefore does not echo the method; a client selects its
result type from the method held in its pending request-ID record. Missing,
extra, wrongly typed, or impossible discriminated result states never cross the
wire as success. They produce exactly one correlated `INTERNAL_ERROR` with
`reason=indeterminate` and `retryable=false`. A mutating handler may already
have completed at that point, so clients must not retry automatically. After
the correlated error is sent, the adapter independently attempts each runtime
or stealth-order projection requested by the completed handler. Projection
failure is logged, does not emit another response, and does not prevent a
sibling requested projection from being attempted.

Schema `date-time` fields are asserted as RFC 3339 values by the Python
boundary. Stable product-metadata, dashboard engine-status, and strategy-update
fields are typed while their explicitly extensible objects may retain additive
telemetry. Span success requires matching outer `outcome` and inner `status`;
a failed rung carries `error`. Managed cancel reports `succeeded` only when
`exchange_cancel_pending=false`, otherwise it reports `accepted_pending`.
Span rung results retain the existing legacy `parent_order_id` field; normal
order projections use `parent_client_order_id`. That inconsistency is frozen
wire debt and must be resolved deliberately before generated bindings are cut.

Result validation is synchronous on the WebSocket event loop and traverses the
full response. This is acceptable for the current low-volume operator surface,
but large bootstrap/list/export projections are a scaling bound to remeasure
before higher-volume clients are supported.

### Version-one methods

The schema and internal dispatch map contain every method below. The remote
browser principal receives all except `v1.runtime.pause` and
`v1.runtime.shutdown`; those two are omitted from bootstrap capabilities and
rejected server-side as unavailable even if a browser constructs raw JSON-RPC.
The internal-health principal receives only `v1.runtime.status`.

| Method | Purpose |
|---|---|
| `v1.session.bootstrap` | Required initial runtime, products, dashboard state, capabilities, and enriched stealth projection |
| `v1.runtime.status` | Authoritative lifecycle/admission/in-flight query |
| `v1.runtime.pause` | Pause or latch startup pause |
| `v1.runtime.resume` | Resume only when the RuntimeController permits it and no execution recovery is unresolved |
| `v1.runtime.shutdown` | Begin drain; success is `accepted_pending` |
| `v1.audit.stealth_lifecycle.requeue` | Idempotently requeue one exact quarantined lifecycle `event_id` |
| `v1.audit.execution_quarantine.review` | Fetch fresh, bracketed Coinbase evidence for one supported internal price-edit quarantine |
| `v1.audit.execution_quarantine.resolve` | Re-fetch the reviewed evidence, require the same digest, and queue exact reconciliation |
| `v1.stealth.list` | Current enriched stealth-order projection |
| `v1.stealth.export` | Lossless active-root backup document |
| `v1.stealth.import` | Creation-only, per-entry import |
| `v1.stealth.create` | Create one managed logical limit order |
| `v1.stealth.plan_span` | Read-only canonical validation and materialization of one deterministic span |
| `v1.stealth.create_span` | Create/resume one deterministic span |
| `v1.stealth.cancel` | Stop automation and request managed withdrawal |
| `v1.stealth.rehide` | Re-arm the same zero-fill revealed strategy |
| `v1.stealth.reprice_now` | Run one manual anchor reprice |
| `v1.stealth.move_revealed` | Audited cancel-and-replace of a revealed placement |
| `v1.stealth.update_price_condition` | Update root price strategy and editable materializations |
| `v1.stealth.clear_all` | Guarded cleanup after cancellations settle |
| `v1.strategy.update_target` | Update root target movement |
| `v1.strategy.update_replacement_limit` | Update the root replacement ceiling without changing its consumed count |

The exact originating-work set is `v1.stealth.create`,
`v1.stealth.create_span`, `v1.stealth.import`, `v1.stealth.rehide`,
`v1.stealth.reprice_now`, and `v1.stealth.move_revealed`. Each delegates
through one explicit `ExecutionCore` method and one atomic
`application_command` admission/in-flight registration and requires `RUNNING`.
Price-condition, target, and replacement-limit edits use one atomic
`application_maintenance` registration and are accepted only after bootstrap
in `RUNNING` or `PAUSED`. Managed cancellation and guarded cleanup use
`application_wind_down`; they remain available through `DRAINING` and are
rejected after `STOPPED`. Status, pause, resume, and shutdown also enter through
`ExecutionCore`; `RuntimeController` owns the asynchronous drain worker.

Runtime status, bootstrap runtime state, and dashboard engine state include
`lifecycle_delivery`: worker/storage availability, counts for `PENDING`,
`LEASED`, `RETRY`, `DELIVERED`, and `QUARANTINED`, total/oldest undelivered
evidence, bounded quarantine details, and last success/error timestamps.
`v1.audit.stealth_lifecycle.requeue` accepts one canonical UUID `event_id` and
crosses no trading-admission boundary. It changes only an exact quarantined row
to `RETRY`, resets that row's attempt budget, and wakes the delivery worker; a
repeat request returns `changed=false` with the row's current delivery status.

Those projections also include `execution_reconciliation`: durable-storage
availability, the unresolved blocking count, and at most 50 exact quarantine
rows with internal `client_order_id`, exchange `order_id`, sync/effect state,
reason, and review eligibility. Resume fails closed while storage is unreadable
or the blocking count is nonzero. Execution-quarantine review and resolution
both require the runtime to be exactly `PAUSED` and use the dedicated
`execution_recovery` in-flight category, so a concurrent Resume cannot cross
the review/commit boundary.

The reviewed recovery is deliberately narrow. Review accepts only an
internally owned, untouched `OPEN`/`REVEALED` placement quarantined for changed
venue terms, with unchanged product, side, size, owner, exchange identity, and
zero local fills. Two Get Order reads bracket fully paginated List Fills. The
current terms must match accepted edit history, differ only by limit price,
and report the entire order `FILLED` and settled. The result returns the old and
new prices, exact fill summary, evidence digests, and a frozen `review_digest`.
Resolve repeats the complete read and rejects drift, then atomically appends
the venue-revision audit, moves sync/effect state to `PENDING`/`NONE`, and
requests the existing two-pass reconciler with Hotpoint automation disabled.
Canonical terminal processing may still create the strategy's configured
hidden fill follow-up; PAUSED admission prevents exchange placement until an
explicit later Resume. Resolution itself never resumes the runtime or
places/cancels an exchange order.

The generic `v1.strategy.update_parent` protocol is removed without an alias.
Target and replacement-limit updates accept only an original root
`client_order_id`; they change future strategy planning and do not rewrite
committed children, fills, or `current_order_replacement`. A price-condition
edit remains root-owned while materializing the resulting threshold onto each
eligible hidden/pending execution child under the existing per-order locks.
Children remain independent execution units, not independent strategy
definitions.

All current clients must complete `v1.session.bootstrap` before enabling
mutations or the span-planning UI. The server is still authoritative for races.
Hotpoint replication has no standalone command: it is the off-by-default
`enable_hotpoint_replication` field on create/span/import.

### Server notifications

Server pushes are JSON-RPC notifications: they contain `jsonrpc`, `method`,
and object `params`, but never an `id`, `result`, or `error`.

| Notification | Projection |
|---|---|
| `v1.projection.runtime` | Coalesced bounded operator-state snapshot plus fresh stealth/metrics reads |
| `v1.projection.stealth_orders` | Enriched order map and repricing statistics |
| `v1.market.ticker` | Newest unsent ticker per product |
| `v1.market.spread_snapshot` | One-second bounded spread aggregate |

Connection registration places the socket behind a notification barrier. All
four notification methods skip it until a valid `v1.session.bootstrap` result
has been sent successfully. The socket is then activated and receives targeted
fresh runtime and stealth-order projections before ordinary live fanout.
Ticker and spread notifications begin with the next live update and are not
replayed. A failed bootstrap remains barred. The authenticated status-only
health principal may request `v1.runtime.status` without bootstrap and never
joins notification fanout; browser principals cannot bypass their bootstrap
barrier merely by sending another method first.

This barrier establishes response-before-notification ordering; it is not a
lossless stream-resume protocol. Notifications carry no sequence cursor, and
the server does not replay market events that occurred before activation.

The unified browser client opens one WebSocket against the HTTP page's same
origin and sends `v1.session.bootstrap` before accepting any projection
notification. It correlates responses by request ID, reports malformed or
unknown variants visibly, polls the read-only `v1.runtime.status` method every
10 seconds while bootstrapped, and reconnects with exponential delay capped at
15 seconds. Socket loss rejects pending reads and classifies an already-sent
creation request as having an unknown outcome; requests are never queued or
replayed onto a replacement connection. Client presentation retains at most
100 logs, 128 market products, 240 navigation rows, and 80 execution-evidence
rows. These client bounds do not replace the server bounds or durable audit
history. The composer submits only reviewed `v1.stealth.create` and
`v1.stealth.create_span` requests while runtime admission is open. It may
explicitly resume a correlated partial span with the exact reviewed payload
and `span_id`; it never offers an automatic retry for an unknown outcome.

Dashboard delivery remains latest-state and bounded. Concurrent direct-order,
position, status, and log mutations update one instance-owned operator store
and coalesce behind one runtime projection publisher. The store keeps every
active direct order plus the newest 1,000 terminal direct orders and the newest
100 logs; durable history remains in PostgreSQL. It does not cache stealth
orders or market metrics. Bootstrap, list, export, catch-up, requested,
runtime, and 30-second safety publications read the fresh detached manager
projection through `ExecutionCore`. The manager releases its cache lock before
one bulk parent-row lookup through injected persistence; lookup failure
degrades to the manager snapshot without enrichment. Bootstrap uses one
stealth read for both its named stealth result and embedded dashboard state.
The product catalog is the startup-selected runtime catalog, not a per-request
file read. Ticker relay retains only the newest unsent update per product.
Client sends time out after two seconds and lagging clients leave fanout.
Spread aggregation uses constant per-product memory.

### Backup document versions

`v1.stealth.export` returns a document with schema
`coinbase.stealth-orders`, version `2`, export timestamp, count, and active
root orders. Version 2 preserves every replayed strategy field, including
`enable_hotpoint_replication`. Follow-ups remain excluded because they are
regenerated by lifecycle behavior.

`v1.stealth.import` accepts versions 1 and 2. The historical unversioned
`export_active_stealth_orders_response` file is recognized explicitly as
version 1. Version 2 requires the canonical schema marker. The explicit
version-1 migration maps the former
`stealth_order_id` wire field to `client_order_id`, defaults the field that
old backups could not represent to `enable_hotpoint_replication=false`, and
returns a warning. Import is admitted as one application command but remains a
per-entry, non-atomic creation workflow; every entry has a result.

The Stage 5B unified console exposes these existing methods without adding a
second command path. Export is a read-only download available to a live
bootstrapped session. Import freezes the parsed document for explicit review,
requires `RUNNING` admission, renders migration warnings and every returned
entry result, and does not offer replay after a sent/unknown or partial outcome.
The same console independently reviews `v1.strategy.update_target`,
`v1.strategy.update_replacement_limit`, and
`v1.stealth.update_price_condition` against the original root
`client_order_id`; successful responses do not optimistically rewrite the
browser projection.

Stage 5C adds independently reviewed `v1.runtime.resume` and
`v1.audit.stealth_lifecycle.requeue` controls. Resume freezes semantic runtime,
admission, in-flight, and lifecycle evidence and is enabled only for a live
exactly-`PAUSED` projection. Requeue freezes one quarantined `event_id` and its
owning `client_order_id`, requires healthy durable delivery, and never opens
trading admission.

Stage 5D adds a reviewed `v1.stealth.clear_all` control without changing the
wire or backend behavior path. The browser freezes every projected logical
`client_order_id` plus operational placement/cancellation evidence, semantic
runtime/in-flight state, and lifecycle-delivery evidence. It requires the exact
confirmation phrase `CLEAR ALL`, is available through all wind-down states
except `STOPPED`, and never removes projected rows optimistically. A proven
pre-send failure alone preserves the exact review for deliberate resend. A
sent timeout, disconnect, malformed success, or other indeterminate outcome is
not replayable.

Stage 6A added no wire method. It centralized one conservative client-side
exposure classifier across navigation, default selection, intervention
eligibility, and cleanup review. Terminal logical rows remain active and show
`CANCEL PENDING` while exchange exposure is unresolved. Only a cancelled row
with explicit null placement/exchange identities, one successful placement,
and no operator cancellation or pending rearm is treated as a proven external
close. Overview and selected-strategy views project condition, sizing, anchor,
status, exposure, repricing, and fee-regime evidence already present in the
authoritative bootstrap and notification payloads.

Stage 6B also adds no wire method. It makes the unified console the sole
supported browser client and retires both standalone HTML prototypes. Creation
review renders fractional target movement as both percentage and underlying
fraction, labels quote-denominated movement in quote units, and exposes anchor
target/max units and the maximum-replacement ceiling. Partial span outcomes
render every failed or not-attempted rung with its `client_order_id`, status,
and available error detail before an operator may deliberately resume the exact
reviewed span. Move-revealed review requires an explicit existing
`StealthMoveReason` value (`manual_user_move` or `operator_reprice`) and freezes
that value into the reviewed request. These presentation safeguards do not
alter the backend method, identifier, admission, or replay contracts above.

The execution-quarantine recovery adds the two audit methods above without a
generic unquarantine API. The console first performs the read-only server
review, displays the price revision and terminal fill evidence, and only then
offers digest-bound confirmation. While any recovery remains unresolved,
Resume is disabled and Private feed health says `Blocked` with the exact
`client_order_id` and quarantine reason rather than describing a durable
reconciliation barrier as a reconnect.

### Stealth message contract rules

- A dashboard request type is considered active only when it is implemented end to end: browser/terminal caller, `dashboard_server.py` handler, bridge method if the handler routes through `StealthOrderBridge`, manager/domain method, and regression coverage.
- Do not document speculative message types as active. If a design is not implemented, keep it in design notes, not in the request/response tables above.
- Strategy navigation displays a family when the parent or any child is
  `HIDDEN`, `PENDING`, `TRIGGERED`, `REVEALED`, or conservatively classified as
  unresolved exchange exposure after automation stops. Terminal parents remain
  visible as containers for active children. A settled terminal-only family is
  omitted only when the shared classifier proves exchange closure.
- `v1.stealth.list`, bootstrap, and `v1.projection.stealth_orders` include revealed orders; the visibility rule is browser-side and does not change backend lifecycle.
- The UI `Rehide` action calls `v1.stealth.rehide` with the existing `client_order_id`; it never creates a duplicate. It disables conflicting row actions while exchange withdrawal is pending and disables Rehide for known executed quantity. Terminal Cancel remains available to supersede a pending rehide.

### Operator cancellation and guarded deletion

`v1.stealth.cancel` succeeds with `client_order_id`, `accepted`,
`exchange_cancel_pending`, authoritative `order`, and `message`. A refusal is
a structured JSON-RPC application error carrying retained order evidence.
Local automation stops durably before
exchange cancellation is requested. An accepted request may still await exchange
confirmation; even a failed request can expose a retained, stopped order needing
reconciliation. The browser never infers exchange cancellation from acceptance.
Cancellation is available while paused/draining and for REVEALED orders.

Clear All first requests canonical cancellations. If any cancellation fails or
remains unresolved, the JSON-RPC error data reports `cleared=false` and
retains all memory, database rows, and recovery history. The operator can retry
only from a fresh review after authoritative cancellation settlement; a sent
or unknown outcome must never be replayed. There is no deferred-delete job.
The structured rejection can report cancellations already requested, so a
correlated rejection is not evidence that no exchange-side work occurred.
Database deletion is
transactionally guarded against active status, pending intent, live placement
identifiers, and unaccounted revealed exposure. Parent deletion similarly refuses
to remove a logical root or placement row needed by unresolved stealth activity.
For a terminal row with no pending intent or active placement identifiers, stale
aggregate revealed quantity is accounted only when every accepted placement
journal entry has matching exchange identity and exact zero-fill REST
`CANCELLED` truth with `CONVERGED` reconciliation, an `APPLIED` terminal effect,
and the required two stable passes. Missing execution state, fill evidence,
identity mismatch, incomplete reconciliation/effect delivery, or any mutable or
indeterminate placement attempt remains unresolved and blocks the entire delete.
Successful cleanup removes terminal canonical stealth rows and secondary reveal
history while retaining lifecycle outbox, lifecycle-history, eligible-snapshot,
event-stream, placement-attempt, and stealth-move evidence. The full reset
utility remains the only supported path that erases those retained relations.
Import remains creation-only and rejects an existing identity rather than
overwriting pending cancellation evidence.

### `v1.stealth.rehide`

Request params: `{"client_order_id": "<existing logical stealth id>"}`.

This is a manual `REVEALED` to `HIDDEN` operation on the same zero-fill stealth
order, not restoration of an already-cancelled order. It preserves the configured
price, reveal/sizing/repricing policies, and parent linkage. Repricing need not be
enabled. The existing revealed-order rearm lifecycle durably records the intent,
withdraws the live placement, and waits for authoritative zero-fill cancellation
confirmation before resetting the hidden cycle. The existing reveal policy then
resumes; a satisfied condition may reveal the order again immediately, subject to
its configured hold/delay. A fill discovered during cancellation prevents rehide.

The success result contains `client_order_id`, `accepted`, `message`, and
`outcome=accepted_pending`; failures use the JSON-RPC error envelope.
`accepted: true` acknowledges durable
intent, **not** confirmed withdrawal or a `HIDDEN` state. Initial exchange rejection
or timeout can leave this request pending reconciliation. The browser renders
authoritative runtime/stealth projections without marking the order hidden
itself. Repeat pending requests must not create another order or placement.

The command originates a new reveal cycle, so it requires atomic `RUNNING`
admission through `ExecutionCore` plus bridge readiness. A lifecycle race that
wins before registration returns `engine_not_admitting`; after registration, a
pause may close new admission while this Rehide finishes under its per-order
lock. Validation, readiness, or persistence failure returns a structured
application error. Ordinary cancellation
remains independently available under its existing contract.

### `v1.stealth.create` high-impact fields

Core fields:
- `product_id`
- `side`
- `total_size`
- `limit_price`
- `reveal_condition`
- `sizing_strategy`
- `target_movement`
- `target_movement_type`

`target_movement_type` is independent of every policy-level `distance_type`.
`P` interprets `target_movement` as a decimal fraction (`0.003` = `0.3%`);
`A` interprets it as an absolute quote-unit price movement (`300` = `$300` for
USD-quoted products). The stealth-manager and span-builder UIs expose this as a
separate Profit Target Type selector.

Policy fields:
- `anchor_repricing_policy`
- `reveal_pricing_policy`
- `follow_up_reveal_direction`

`follow_up_reveal_direction` supports `same` and `opposite` and defaults to
`opposite`. The standalone stealth-manager UI emits only these enum values;
`above` and `below` are reveal-condition directions, not follow-up policy values.

New single-order, span, and import creation crosses one strict, side-effect-free
policy validator before persistence. The schema and structural decoder retain
`price`, `time_delay`, `spread`, `cumulative_volume`, `product_ratio`, and
recursive `composite` variants for historical projection and backup
compatibility. The new-origination boundary currently admits only `price`,
`time_delay`, and `spread`; it rejects `cumulative_volume`, `product_ratio`,
and `composite` until their live evidence semantics are authoritative.
Unsupported fields, non-finite or out-of-range values, invalid
hold/delay/jitter relationships, empty composites, excessive nesting, and
invalid embedded reveal-pricing policies are rejected rather than silently
normalized. The schema retains `fixed`, `adaptive`, and `tranche` sizing, but
new originations admit only `fixed` and `tranche`; adaptive sizing is rejected
while its runtime volume providers are placeholders. Tranche values are
strictly increasing cumulative fractions ending at exactly 1. Historical row
hydration remains tolerant and existing persisted rows remain projectable.

`anchor_repricing_policy` is optional. Omitting it or sending
`{"enabled": false}` preserves normal order behavior. When enabled, the
creation boundary accepts and strictly validates:

- `enabled`
- `reference_price_source`: `last_trade`, `midpoint`, or `top_of_book`
- `distance_type`: `A` absolute quote units or `P` percentage fraction; this
  selector applies only to `target_distance` and `max_distance`
- `target_distance`: fraction of the live reference in `P`, quote units in `A`
- `max_distance`: fraction of the live reference in `P`, quote units in `A`
- `update_mode`: `adaptive` or `fixed`
- `fixed_interval_seconds`
- `allow_revealed_reprice`
- `min_price_change`: always absolute quote units
- `hysteresis_bps`: always basis points relative to the current price
- `min_reprice_interval_seconds`
- `max_reprices_per_hour`
- `post_only_required`
- `converge_to_target`
- `inherit_to_follow_ups`
- `slide_mode`
- `max_step_per_reprice`: always absolute quote units
- `volatility_sensitivity`
- `max_reprice_window_seconds`
- `require_minimum_volume`
- `enable_spread_monitoring`
- `max_spread_bps`
- `follow_up_retreat_distance`: always a percentage fraction, independent of
  `distance_type` (`0.0005` = 5 bps)
- `follow_up_retreat_jitter`: unitless fraction from 0 through 1

New order, span, and import-entry payloads reject unknown policy fields or enum
values, non-finite numeric values, invalid integer/boolean fields, negative
unit-bearing distances, `max_distance < target_distance`, a reprice window
shorter than its minimum interval, volatility sensitivity outside 0.1 through
2, and retreat jitter outside 0 through 1. Legacy persisted policies remain
leniently hydrated so an old or partial row does not become unloadable.

The span builder sends one declarative base policy to
`v1.stealth.create_span`; the server planner materializes a policy for every
execution unit. For zero-based span index `i`, it adds the same nonnegative offset to
`target_distance` and `max_distance`: `i * price_step` for `A`, or
`i * (price_step / start_price)` for `P`. The backend remains responsible for
applying BUY/SELL direction. Percentage spacing is exact in quote units at the
configured start price and then scales with the live reference; use `A` for
fixed quote-unit spacing. In Parent+Children mode, the per-child values are
derived execution materializations of the root span policy, not independent
child strategy choices.

### `v1.stealth.plan_span`

This read-only query accepts the exact `CreateSpanParams` shape documented for
`v1.stealth.create_span`, including a canonical UUID `span_id`. It executes
the same Python planner used by creation and returns the canonical
`creation_mode`, `size_distribution`, requested/effective totals, and an
ordered non-empty `orders` array. Each planned rung contains its index,
deterministic `client_order_id`, optional `parent_order_id`, product, side,
normalized size and price, canonical reveal condition, and materialized anchor
policy.

Planning validates product-grid prices and sizes, allocation, hierarchy,
reveal/sizing/anchor policies, target movement, and deterministic rung
identities. It performs no persistence, exchange work, admission registration,
or projection broadcast and remains available through the transport-neutral
query port when runtime origination is closed. The browser still bootstraps its
session before invoking it. A plan does not reserve an identity; creation must
submit the exact reviewed payload and `span_id`.

### `v1.stealth.create_span`

Request shape:

```json
{
  "jsonrpc": "2.0",
  "id": "caller-generated-request-uuid",
  "method": "v1.stealth.create_span",
  "params": {
    "span_id": "UUID idempotency key",
    "product_id": "BTC-USDC",
    "side": "BUY",
    "order_count": 4,
    "start_price": 100,
    "price_step": 2,
    "total_size": 8,
    "size_distribution": "equal",
    "creation_mode": "parent_children",
    "reveal_condition": {"type": "price", "price_threshold": 98, "direction": "below", "hold_duration_seconds": 0}
  }
}
```

The remaining span-level fields use the corresponding
`v1.stealth.create` policy names: `reveal_pricing_policy`,
`sizing_strategy`, `follow_up_reveal_direction`, `max_order_replacements`,
`target_movement`, `target_movement_type`,
`anchor_repricing_policy`, `enable_hotpoint_replication`, and `notes`.
`creation_mode` is `independent_parents` or `parent_children`; distribution is
`equal`, `ascending`, `descending`, or `pyramid`. BUY rungs step downward and
SELL rungs step upward. Even pyramids retain exactly the requested count (for
example, four weights are `1,2,2,1`). Prices and sizes are product-normalized
before the first write; duplicate effective prices and an effective total too
small to allocate one base increment per rung are rejected.

Each `span_id` deterministically derives its rung `client_order_id` values.
An explicit identical resume returns matching durable rungs as `existing` and
creates only missing rungs. Reusing the same `span_id` with different
immutable fields is a conflict. In Parent+Children mode every child links
directly to the deterministic rung-zero root; strategy is supplied once at
span level and per-child values are derived execution materializations.

The correlated result contains a `span` object with `status`
(`success`, `partial`, or `error`), requested/effective totals, aggregate
counts, and ordered rung results (`created`, `existing`, `failed`, or
`not_attempted`). Planning errors create no orders. Runtime creation stops at
the first failed rung but does not cancel or delete prior successes; after a
correlated partial result, explicitly submit the same reviewed request to
resume. Never automatically replay a sent request whose transport outcome is
unknown; inspect authoritative strategy state first. This is explicitly not an
all-or-nothing database transaction. The command is originating work and
requires `RUNNING` admission.

The Python `order.create_stealth_order_span()` function exposes the same
contract. Legacy `order.create_limit_order_span()` is a compatibility adapter
that now creates `max_order_count` independent equal-sized roots through this
path. Its `delay_in_secs` and `post_only` arguments remain accepted but are
deprecated; server-coordinated creation does not sleep between rungs. The
supported `python -m main` composition installs the same `ExecutionCore` used
by the dashboard plus a detached product-metadata reader for optional legacy
price camouflage. The compatibility module retains no bridge or manager
capability. A direct span call raises `RuntimeError` when the runtime is not
admitting; `create_limit_order_span()` preserves its legacy per-order error
response shape for that rejection.

## 4) Internal Runtime Control API

`core/runtime_controller.py` exposes:
- `get_runtime_controller()` singleton accessor
- `check_admission(category)` gate
- `track_inflight(category)` context manager
- `track_admitted_inflight(category)` atomic admission/accounting context
- `track_maintenance_inflight(category)` atomic post-bootstrap maintenance
  admission/accounting context
- `complete_startup()` sole `STARTING` readiness transition
- `startup_pause_pending()` startup-latch inspection
- `lifecycle_snapshot()` coherent `(state, is_admitting, is_stopping)` status
- `admission_interlocks_snapshot()` typed non-lifecycle origination gates
- `set_admission_interlock(reason, active=...)` reason-owned admission control
- `request_pause()`, `resume()`, `request_shutdown()`
- `begin_shutdown_drain(timeout_seconds)` runtime-owned asynchronous drain
  startup with synchronous fallback
- `request_shutdown_from_signal()` lock-free sticky signal-handler handoff
- `drain_and_stop(timeout_seconds)`
- `register_stop_hook(name, hook)` returns `True` when queued; while effective
  state is `DRAINING` it invokes and tracks the hook immediately, and after
  `STOPPED` it invokes outside the already-published terminal result
- `register_admission_open_hook(name, hook)` / `unregister_admission_open_hook(name)`
  publish RUNNING-transition callbacks outside controller locks; registration
  while RUNNING is level-triggered
- `start_startup_component(name, start, stop)` atomically registers then starts
  one bounded component only while state is `STARTING`

`INFLIGHT_APPLICATION_COMMAND` is the shared category for the six explicit
originating `ExecutionCore` commands. `INFLIGHT_APPLICATION_MAINTENANCE` covers
the three strategy edits admitted atomically in `RUNNING`/`PAUSED`, and
`INFLIGHT_APPLICATION_WIND_DOWN` covers managed cancel and guarded cleanup
until `STOPPED`. Autonomous reveal, anchor repricing, and Hotpoint placement
retain their existing worker-specific registration paths.

`AdmissionInterlockReason.PRIVATE_USER_FEED` closes all originating categories
while leaving cancellation, fill processing, persistence, and repair admitted.
Clearing it can reopen admission only if lifecycle state is already `RUNNING`;
it never resumes a manual or safety `PAUSED` state.

`drain_and_stop()` is single-owner. Concurrent callers do not execute hooks a
second time; they receive the owning drain's terminal `DrainResult`. Timeout
values must be finite, non-negative, and within the platform wait limit.

Dashboard `engine_status` includes the RuntimeController `engine_state` sampled
when OrderEngine publishes status. `running` means background startup completed
and RuntimeController currently admits originating work; it would be false in
a sample taken during STARTING, PAUSED, DRAINING, or STOPPED.
The nested `user_feed` object reports generation, phase, bootstrap size,
generation-inflight count, private queue depth, and keyed-dispatcher pending,
queue, and active-key counts from one processor snapshot. It also reports
`desynchronization_count` and `last_desynchronization`. The count covers first
desynchronization transitions in the current process. The last incident is
sticky across later successful connection generations and contains
`observed_at`, `generation`, `reason`, and a bounded `details` object restricted
to diagnostic channel, sequence, event, timeout, internal `client_order_id`,
missing-field, queue, and truncated exception context. It is operational
telemetry, resets on process restart, and is not durable execution evidence.
The phase uses the canonical lowercase `UserFeedPhase.value` wire strings:
`awaiting_snapshot`, `bootstrapping`, `live`, or `desynchronized`.
The runtime payload also reports `admission_interlocks`. The nested
`public_feed` object reports aggregate availability plus bounded replica and
continuity health. The browser renders Browser, Public, and Private health
independently and never treats browser connectivity as Coinbase-feed health.
An unresolved `execution_reconciliation` row takes precedence in the Private
card and is rendered as a durable operator-review block, regardless of the
current private-feed phase.
`threads_active` counts only engine-private connections and workers; it is not
a process-wide count and does not include `PublicMarketDataComponent` threads.
`v1.runtime.status` is the live state authority after the engine stop
hook's final DRAINING sample.

`OrderEngine.prepare_for_global_drain()` is the early ordered hook. It sets the
local stop event only when background startup is incomplete; for a fully
started engine it publishes the non-running DRAINING sample while preserving
fill/event workers until the stealth bridge has stopped. The later
`OrderEngine.stop()` hook sets the event unconditionally and performs component
cleanup.

Inflight categories used by callers include:
- `INFLIGHT_REST_PLACE`
- `INFLIGHT_REST_CANCEL`
- `INFLIGHT_FILL_PROCESSING`
- `INFLIGHT_STEALTH_REVEAL`
- `INFLIGHT_DB_WRITE`
- `INFLIGHT_STOP_HOOK` (reported only when a DRAINING-time late stop hook
  exceeds the drain wait)

## 5) Error-Handling Guidance

- Use domain-specific exceptions from `core/exceptions.py`.
- WebSocket handlers return structured JSON-RPC errors, never raw tracebacks.
- Analytics may degrade with structured errors. Startup reconciliation and
  scheduler integrity are fail-closed readiness boundaries; do not describe
  them as universally fail-soft.

---

Last reconciled with checkout: 2026-11-30
