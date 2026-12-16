# Data Models Reference

Reconciled with the `prod` checkout on 2026-11-29. Current source and tests
remain the evidence for runtime behavior.

This document is a current navigation reference. `core/models.py`,
`core/enums.py`, `database/order.py`, and `database/schema.py` are the evidence
for the current runtime and persistence surface.

## Core Typed Models (`core/models.py`)

### `Order`
Represents a tracked order in memory.

Key fields:
- `client_order_id` (internal primary identifier)
- `product_id`
- `order_side` (`OrderSide`)
- `status` (`OrderStatus`)
- `size`, `price`, `filled_size`
- `order_id` (exchange identifier, optional)
- `product_type` (`ProductType`)
- `custom_metadata`

### `Product`
Product metadata used for precision, min size, and product type behavior.

### `Position`
Futures position snapshot (`product_id`, `side`, `number_of_contracts`, etc.).

### `Wallet`
Account wallet balance snapshot.

### `FollowUpOrderTemplate`
Canonical structure used for follow-up order generation.

### `RevealExecutionPlan`
Resolved reveal execution intent for a stealth order.
Includes submitted price, source, policy, market context, target movement source, and post-only flag.

### `StealthMovePlan` / `StealthMoveResult`
Planning and execution result structures for move-revealed flow.

### `ManualMoveCommitResult`
Typed persistence result for manual cancelled-parent creation. It carries a
`ManualMoveCommitOutcome` plus the durable move and replacement IDs when one
already exists or was created; callers do not infer replay/conflict from an
integer or exception.

### Terminal follow-up records

- `TerminalFollowUpOrigin` identifies one terminal cause by source placement
  `client_order_id` plus `FollowUpKind`; it also carries optional exchange-ID
  corroboration, the source stealth owner, and the flat root.
- `TerminalFollowUpChildIntent` is the fully normalized hidden-child payload
  supplied to the atomic database owner.
- `TerminalFollowUpCommitResult` reports the immutable durable decision,
  optional child ID, committed cancellation replacement count, replay state,
  and any identity conflict.

### Hotpoint records

- `HotpointAcceptedPlacement` carries the internal client identity, accepted
  exchange identity, product, side, size, and price into one atomic local
  finalization call.
- `HotpointPlacementHistory` is strict persisted restart evidence for one
  committed rate-limit slot, including its Unix epoch timestamp.
- `HotpointDecayCandidate` retains internal and exchange order identities
  separately; local correlation uses the former and Coinbase cancellation uses
  the latter.

### `RepricingPolicy`
Strongly-typed anchor repricing policy with normalization and helper methods.
Serialized into `stealth_orders.anchor_repricing_policy_json`.

`distance_type` controls only `target_distance` and `max_distance`: `P` stores
a fraction of the live reference and `A` stores absolute quote units.
`min_price_change` and `max_step_per_reprice` are always quote units,
`hysteresis_bps` is always basis points, `follow_up_retreat_distance` is always
a percentage fraction, and `follow_up_retreat_jitter` is unitless. New storage
input is strictly validated before normalization; `from_dict()` remains
lenient for hydration of legacy persisted rows.

### TypedDicts
- `MarketData`: current market snapshot for stealth evaluation/repricing.
- `RepricingState`: mutable per-stealth runtime state persisted in JSONB.
- `PendingRearmState`: exact placement identity and persisted cancellation intent.

## Canonical Enums (`core/enums.py`)

High-impact enums:
- `OrderSide`, `OrderStatus`, `StealthOrderStatus`
- `ProductType`, `TargetMovementType`
- `RevealPricingPolicy`, `RevealPriceSource`, `RevealConditionType`
- `RepricingReferenceSource`, `RepricingDistanceType`, `RepricingUpdateMode`
- `FollowUpKind`, `TerminalFollowUpDecision`, `StealthMutationKind`,
  `StealthMoveReason`
- `StealthLifecycleEvent`
- `ManualMoveCommitOutcome`
- `OrderPlacementOutcome`, `CancelRequestOutcome`
- `EventStreamType`, `EventSourceChannel`
- `EngineState`, `AdmissionInterlockReason`, `WebSocketEventType`, `UserFeedPhase`,
  `PublicFeedReplicaPhase`, `PublicFeedObservationType`,
  `MarketContinuityCause`, `PublicTickerStructureFault`
- `OperatorRpcMethod`, `OperatorNotificationMethod`, `OperatorOutcome`,
  `OperatorErrorReason`, `OperatorRpcErrorCode`

Use enums instead of string literals in new behavior.

The operator enums define the fixed JSON-RPC vocabulary. Method-specific
parameter structure remains owned by `operator_api/schema.json`; the RPC `id`
is correlation metadata and is never an order identifier.

`WebSocketEventType` is the authenticated wire kind (`snapshot`, `update`, or
`patch`) and must not be substituted for the lifecycle `OrderStatus` carried
inside an order row. `UserFeedPhase` is connection-generation state only:
`AWAITING_SNAPSHOT`, `BOOTSTRAPPING`, `LIVE`, or `DESYNCHRONIZED`.
`AdmissionInterlockReason.PRIVATE_USER_FEED` is a process-local, typed reason
that closes origination independently of `EngineState`; clearing it cannot
change a manual or safety `PAUSED` lifecycle state.
`PublicFeedReplicaPhase` and `PublicFeedObservationType` describe passive,
process-local public-feed diagnostics only; they carry no ticker-admission,
reconnect, continuity-boundary, or strategy authority.

`MarketContinuityCause` describes why ordered market evidence became
unprovable. `PUBLIC_TICKER_QUEUE_LOSS` and `STEALTH_MARKET_QUEUE_LOSS` require
exact positive per-product counts proven by local discard. An
`AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL` carries interval count and longest
monotonic duration but never a missing-event count.
`PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE` is an unknown-count fail-closed cause.
`PUBLIC_TICKER_STRUCTURE_INVALID` is also unknown-count evidence: the public
ticker occurrence could not be assigned safely, so every configured public
source is affected without inventing a per-product discarded-event count.

## Public Ticker Structural Admission

Raw JSON values remain the cross-replica occurrence identity. Before enqueue,
the public component admits only dictionary ticker events with list `tickers`
containers and dictionary rows whose nonempty, whitespace-exact `product_id`
is one of the configured public sources. `PublicTickerStructureFault` provides
fixed process-local diagnostic categories for invalid event/container/row and
invalid or unconfigured identity evidence.

Valid configured siblings retain their wire order. Any rejected sibling adds
one unknown-count all-configured-product continuity boundary to the filtered
event. If no row survives, an empty `tickers` control carrier delivers that
boundary through the same bounded queue without representing a market
snapshot. Structurally valid empty lists remain no-op evidence. This boundary
precedes numeric admission: a structurally valid row with an unusable numeric
field still follows the field-level sentinel policy below.

## Public Ticker Numeric Admission

The public component retains the Coinbase ticker dictionary shape but admits
only finite consumed numeric evidence before strategy publication. `price`,
`best_bid`, and `best_ask` use `0.0` as the existing unavailable sentinel when
a present value is Boolean, malformed, overflowing, non-finite, or negative.
`volume_24_h` follows the same finite nonnegative rule. Missing fields remain
unavailable without being classified as malformed.

This is field-level evidence, not a `MarketContinuityBoundary`: the ordered
sanitized ticker lets price and spread evaluators reset only the continuous
condition whose required field is unavailable while retaining valid sibling
evidence. The raw event remains the deduplication and queue-recovery identity.
Fixed per-field counters are process-local diagnostics, not persistence,
exchange evidence, or strategy authority.

## Market Continuity Boundary (`core/market_continuity.py`)

`MarketContinuityBoundary` is an immutable process-local value containing:

- ordered, deduplicated `MarketContinuityCause` values;
- ordered, deduplicated affected product IDs;
- optional exact positive discard counts for affected products;
- aggregate blind-interval count; and
- longest observed aggregate blind duration.

Construction rejects empty/invalid products and mismatched cause/evidence
pairs. Merge sums exact counts and interval counts, retains the longest blind
duration, and preserves the union of causes/products. It is ordered control
evidence carried through bounded public and stealth FIFOs, not database truth,
exchange execution evidence, or an order identifier.

`EngineState.STARTING` is the initial fail-closed runtime state. It permits
cancellation, fill handling, and DB completion but rejects originating work.
`RuntimeController.complete_startup()` is its sole admission-opening exit;
startup pause requests cause that exit to publish `PAUSED` instead of
`RUNNING`. Startup component registration/start and component-local publication
locks prevent new worker activation or readiness revival after stop wins;
concurrent drain callers share one terminal result. `STOPPED` is a logical
admission/accounting boundary: bounded joins and drain timeouts can leave
cooperative daemon work finishing afterward.
Typed admission interlocks additionally make a `RUNNING` lifecycle
non-admitting without mutating that lifecycle. Always-allowed cancel, fill, and
database categories remain available until `STOPPED`.

### Stealth Status Semantics

- `HIDDEN`, `PENDING`, and `TRIGGERED`: no active exchange placement should exist.
- `REVEALED`: one or more placements have been submitted; the latest active placement may be tracked in `anchor_repricing_state_json`.
- `ERROR`: an exchange placement was rejected or could not be proven accepted.
  It is terminal and is not automatically retried.
- `EXECUTED` and `CANCELLED`: terminal local states, but reconciliation still matters if exchange evidence later contradicts local assumptions.
- `OrderStatus.CANCELLED` describes an exchange placement, not a command to stop its logical stealth order. Confirmed zero-fill Rehide/reprice returns the same stealth order to `HIDDEN`; external cancellation retains the existing replacement policy. Intentional project cancellation stops triggers and new follow-ups immediately, with exchange withdrawal tracked separately until confirmed. A racing fill remains real execution and does not remove the intentional stop.

Do not add a new stealth status unless the transition is backed by persistence, dashboard display, lifecycle/audit events, and regression tests.

## In-Memory Runtime Structures

### `UserStreamEnvelope` (`core/user_feed_processor.py`)

Immutable private WebSocket transport record containing `channel`, connection
`generation`, connection-global `sequence_num`, Coinbase `timestamp`, and the
complete event tuple. It remains intact in user, futures-balance, and
private-heartbeat traffic while all three sources traverse one ordered private
reducer queue, so stale generations can be rejected before state mutation.

### `OrderBook` (`core/orderbook.py`)
Primary mutable structures:
- orders map (`client_order_id -> order payload`)
- parent map (`root_client_order_id -> parent entry`; roots only)
- child-to-parent map (every linked row; disjoint from the parent map)
- position map
- follow-up claim ledger (a disposable same-process fast guard, never durable
  completion or restart evidence)

### Exact execution records (`core/models.py`)

- `OrderExecutionObservation`: immutable provisional cumulative order evidence
  with authenticated-envelope metadata. `total_fees` may be finite and signed;
  the raw audit retains it while the execution-state high-watermark remains a
  nonnegative conservative summary.
- `ExecutionWorkItem`: one durable placement identity and its current
  reconciliation/effect state.
- `AuthoritativeFill`: one exact REST historical-fill entry.
- `AuthoritativeExecutionSummary`: validated aggregate plus complete exact fill
  set used by lifecycle consumers.
- `ReconciliationPassCommit`: atomic persistence outcome, including newly
  inserted entries and any released stable summary.

### Dashboard State (`dashboard_server.py`)
`engine_state` includes:
- orders
- positions
- stealth_orders
- engine_status, including bounded current-process authenticated-feed
  desynchronization telemetry under `user_feed`
- logs
- market_metrics

## Database Schema

`database/order.py` owns the canonical table definitions and forward
migrations. `database/schema.py` owns the single ordered additive bootstrap:
`SCHEMA_INITIALIZERS` defines dependency order and `REQUIRED_TABLES` exposes
the 15-table required trading set. `verify_database_schema()` confirms it
exists; `inspect_runtime_database()` enforces public-table ownership and
returns table counts; and the fresh/existing verifiers apply the selected state
contract. Foreground deployment enters through `scripts/deploy_runtime.sh`,
which composes the database-only `scripts/bootstrap_runtime_database.sh`.
Explicit existing mode requires all 15 tables, nonempty trading state, and
unchanged required-table row counts across bootstrap. Test provisioning and
destructive reset recreation invoke the same schema implementation directly.
`main.py` assumes that step already succeeded. Lazy analytics tables
(`market_tick` and `market_candle_1m`) are outside the required set and are the
only additional public tables allowed by either deployment mode.

Database-backed order rows are the durable authority. Runtime manager caches
are working execution state, while dashboard state, event-stream rows,
lifecycle history/snapshots, and latest lifecycle markers are projections.
Stealth lifecycle producers commit canonical state and outbox evidence in one
transaction. Lifecycle event-stream/history/eligible-snapshot projections are
therefore durable and retryable but remain non-authoritative. Lifecycle history
and snapshots have no foreign key to mutable canonical rows and survive
ordinary guarded stealth cleanup. Reveal history retains its cascading,
best-effort contract, while non-lifecycle event-stream sources retain their
source-specific contracts.

### `order_parent`
Stores strategy roots, linked logical children, and distinct exchange-placement
rows under one flat hierarchy.

Key columns:
- `client_order_id` (unique)
- `parent_order_id` (root parent link for children)
- `execution_owner_client_order_id` (nullable lifecycle-projection owner;
  logical stealth rows own themselves and distinct placements name their SID)
- `product_id`, `side`, `size`, `price`, `status`
- `target_movement`, `target_movement_type`
- `max_order_replacement`, `current_order_replacement`
- `externally_created` (durable ownership marker for shared-account replay;
  terminal external runtime caches may be evicted only after this is persisted)
- `enable_hotpoint_replication` (strategy opt-in) and
  `auto_placed_by_hotpoint` (placement provenance)

`get_parent_orders()` returns every row despite its legacy name. Startup and
periodic cache hydration classify the returned rows solely from the persisted
`parent_order_id`: a row with no link is a root; a linked row is a child and
must point directly to a retained root. The two in-memory maps are mutually
exclusive. Missing, self, nested, or excluded-root links reject the complete
snapshot so the last known-good maps remain installed. Hydration copies the
root's persisted replacement counters and never derives replacement budget
consumption from child count.

An accepted Hotpoint placement inserts its root and matching
`order_execution_state` row in one transaction. The root has no parent,
disables replication, and carries Hotpoint provenance. A failure in either
write leaves neither row.

### `stealth_placement_attempts`

Non-cascading placement-attempt journal for reveal, post-only retry, and
move-revealed submissions. A `PREPARED` row, its placement `order_parent`, and
`REVEAL_ATTEMPTED` outbox occurrence are committed atomically before REST.
Accepted finalization atomically records the Coinbase `order_id`, execution
identity, accepted stealth state, and `REVEAL_SUCCEEDED`. Final rejected or
indeterminate placement evidence commits the attempt/parent failure,
canonical `ERROR`, and `REVEAL_FAILED` together.
`PREPARED`, `INDETERMINATE`, and `QUARANTINED` rows are inspected through fully
paginated Coinbase List Orders history before stealth hydration. Guarded
stealth cleanup retains this evidence; the full operator reset erases it.

Its immutable intent fields include attempt kind, placement and logical/root
`client_order_id` values, product, side, size, price, post-only flag, target,
replacement limit, and context. Mutable recovery evidence is limited to the
typed attempt status, exchange `order_id`, bounded failure reason, recovery
count, and timestamps.

### `stealth_lifecycle_outbox`

Non-cascading transactional lifecycle outbox storage. Each row carries a
unique UUID `event_id`, contract version, logical and flat-root
`client_order_id` values, optional placement `client_order_id`, optional
Coinbase `order_id` evidence, enum-backed lifecycle event, explicit
`status_from`/`status_to`, UTC occurrence time, bounded failure reason, and a
JSON object context. An identity-backed `outbox_id` plus the
`(client_order_id, outbox_id)` index provides deterministic per-logical-order
delivery order. Contract version 2 adds generic `ERROR`; version 3 requires the
complete event-time product, side, status, quantity, price, condition, and
market context used by delayed projection. Versions 1 and 2 remain readable;
version 1 cannot carry `ERROR`.

The table deliberately has no foreign key to canonical order rows, so guarded
stealth cleanup cannot cascade away transition evidence. The internal insert
helper accepts a caller-owned cursor and has no auto-committing public wrapper.
Operation-specific producers lock and validate canonical state, write its
complete mutable snapshot, and insert ordered transition rows through that
same transaction.

Mutable delivery metadata includes `delivery_status`, `attempt_count`,
`next_attempt_at`, lease owner/expiry, bounded last error, delivery/quarantine
timestamps, and delivery update time. The dispatcher claims due or expired
leases while blocking later rows in the same logical lane. Event stream,
lifecycle history, eligible snapshot, latest marker, and `DELIVERED`
acknowledgement commit atomically; failure rolls them all back before retry or
quarantine metadata is written. Version-3 delivery reads event-time context,
not later canonical values. Guarded cleanup blocks globally while any row is
not delivered. Once delivery completes, ordinary cleanup retains the outbox,
lifecycle history, and eligible snapshots; only the full operator reset erases
them.

### `terminal_follow_up_decisions`

Durable first-decision ledger for ordinary terminal follow-up origination.
Its composite primary key is `(source_client_order_id, follow_up_kind)`, so
filled and cancelled causes remain independent. `source_exchange_order_id` is
corroboration rather than identity; `source_stealth_order_id` and
`root_client_order_id` preserve ownership evidence. `decision` is one
`TerminalFollowUpDecision`, and `follow_up_client_order_id` is non-null and
unique only for `CHILD_CREATED`.

The first final row is immutable. Successful managed creation inserts this row
in the same transaction as the hidden `stealth_orders` child, flat pending
`order_parent` child, and—only for `CANCELLED`—the root replacement-count
increment. A no-child final decision is durable by itself. Transient failures
leave no row and remain retryable. Historical rows are not inferred or
backfilled.

### Parent/child strategy authority

Children are independent execution units, not independent strategy
definitions. A flat-linked child owns its limit/size, lifecycle state, fills,
condition timing, active placement identifiers, and repricing history. The
root owns the strategy definition, including profit target, reveal-condition
template, reveal pricing/sizing policy, follow-up direction, replacement
budget, and hotpoint opt-in.

Exchange lifecycle projection follows a separate ownership rule. Every new
logical stealth row stores its own SID as `execution_owner_client_order_id`;
every distinct reveal/move placement stores the SID it executes for. The
guarded status write always targets the exact placement and targets the owner
only when that row exists, owns itself, shares the placement's flat strategy
root, and agrees with optional accepted-placement index evidence. The shared
strategy root receives a status only when it is the persisted execution owner;
flat `parent_order_id` linkage is never an ownership fallback. External or
compatibility rows with no owner remain exact-row-only. Invalid owner evidence
keeps exact truth where possible, pauses runtime admission, and suppresses
strategy origination. The same statement accepts different placement and
logical statuses for zero-fill rearm.

Parent+Children spans intentionally materialize the same absolute initial
price threshold on every member; Independent Parents instead adjust each
standalone root's threshold relative to its own rung. A price-based follow-up
stores an execution-specific condition derived from the root strategy and the
filled child's target. Its `_follow_up_reveal_derivation` metadata records the
original basis target and generation so a later root threshold edit can
recompute hidden descendants immediately. Child `order_parent` target columns
remain compatibility/audit copies; runtime profitability planning resolves the
current root row and must not let a stale child copy override it.

### Declarative span plans

`business/stealth_order_span.py` defines immutable `StealthSpanPlan` and
`StealthSpanOrderSpec` records. A plan contains normalized prices/sizes and
deterministic per-rung `client_order_id` values; it is not persisted as a new
table. `StealthSpanCreationMode` and `StealthSpanSizeDistribution` define the
accepted request values. Aggregate and per-rung result enums distinguish
`success`/`partial`/`error` and
`created`/`existing`/`failed`/`not_attempted` without treating a partial batch
as atomic success.

### `stealth_orders`
Primary stealth order state table.

Key columns:
- `stealth_order_id` (unique)
- `parent_order_id` (stealth follow-up linkage)
- size and status fields (`total_size`, `revealed_size`, `remaining_size`, `executed_size`, `status`)
- condition fields (`reveal_condition_type`, `reveal_condition_json`, hold timestamps)
- reveal execution policy (`reveal_pricing_policy`; defaults to `configured_limit`)
- follow-up reveal direction (`follow_up_reveal_direction`; defaults to `opposite`)
- accepted placement history (`revealed_orders`; a JSON array whose entries
  must remain objects across subsequent lifecycle commits)
- policy/state JSONB (`anchor_repricing_policy_json`, `anchor_repricing_state_json`, `sizing_strategy_json`)
- lifecycle fields (`last_lifecycle_event`, `failure_reason`)

`anchor_repricing_state_json` is also the active-placement pointer for revealed stealth orders. Important keys include:
- `active_placement_client_order_id`
- `active_exchange_order_id`
- `active_exchange_price`
- `current_logical_limit_price`
- `reveal_condition_price_offsets` maps each absolute reveal-price field path to its offset from the configured limit. Root keys retain their field names; composite keys include child indexes (for example, `conditions.0.price_threshold`). New paths, including legacy composites with ambiguous field-only keys, capture offsets from current stored thresholds before the next reprice. Manual threshold edits invalidate the map in the same persisted update; hold-duration-only edits preserve it.
- `pending_rearm` (desired hidden price, source placement `client_order_id`, source exchange `order_id`, source placement size, reason, request timing, and `return_to_hidden`; written before REST cancel and retained until exact terminal truth; absent `return_to_hidden` defaults to rearm for backward compatibility)
- `operator_cancel_requested_at` is the durable intentional-stop marker, persisted with local `CANCELLED` before REST. It survives acknowledgement/fills/restart, unlike `pending_rearm`, and suppresses new follow-ups/replication from that logical order without cancelling already-created children. Ordinary project withdrawal reuses `pending_rearm.return_to_hidden=false`; timeouts/rejections retain identifiers for exact reconciliation. Never infer stop intent solely from legacy `CANCELLED` status or notes.
- `reveal_armed_at` (start of the current hidden time-delay cycle; reset only after authenticated cancellation returns a revealed placement to hidden)
- A manual Rehide uses the same `pending_rearm` with `reprice_reason="rehide"`, unchanged desired configured price, and default `return_to_hidden=true`. It does not advance repricing metrics. The reveal-history audit classifies it as `reveal_event_type="rehide"`, not `reprice`. Existing `reveal_armed_at` also selects fresh placement IDs on later reveals when anchor repricing is disabled.
> Note: `reveal_pricing_policy` is a first-class `stealth_orders` column and
> is restored during both startup and lazy hydration.
> `follow_up_reveal_direction` is also a first-class column and is restored
> during both startup and lazy hydration; legacy rows default to `opposite`.
> `revealed_orders` entries are hydrated only as JSON objects. A malformed
> scalar entry fails that row and leaves batch hydration incomplete rather
> than silently dropping its placement ownership.

### `stealth_order_snapshots`
Lifecycle/event snapshots with market context. The logical
`stealth_order_id` is retained without a canonical-row foreign key so delivered
snapshots survive ordinary cleanup.

Derived `market_spread` is present only for a positive finite coherent bid/ask
pair. Crossed or otherwise unavailable quote evidence derives no negative or
false zero spread; durable lifecycle delivery and existing nullable fields are
otherwise unchanged.

### `stealth_order_reveal_history`
One row per reveal/reprice placement event.
Contains placement IDs, exchange IDs, trigger context, and reference-price
audit data. This remains a secondary best-effort projection and follows the
canonical stealth row's cascading ordinary cleanup.

### `stealth_order_lifecycle_history`
Immutable lifecycle transition history rows for stealth state machine events.
Its event and outbox identities remain independently queryable after ordinary
cleanup; no foreign key ties it to the mutable canonical row.

### `order_moves`
Parent-order move/premark audit table. A partial unique index permits one
unfinished `move_on_cancel` row per original root. Automatic cancellation
finalization and manual creation both lock the original parent row before
completion so only one concurrent path creates a replacement. Automatic
finalization updates the exact pending row and inserts its replacement inside
that transaction; it does not create a second completed audit row or a live
exchange placement.

Manual rows may carry nullable `manual_move_command_id` (UUID) and
`manual_move_command_fingerprint` (64-character SHA-256 hex). A partial unique
index covers non-null command IDs. Exact ID-plus-fingerprint retries replay the
stored `move_id` and replacement `client_order_id`; changed payload/root reuse
conflicts. Existing rows are not backfilled. Completed audit rows remain
one-to-many per original root, so the command index is not a completed-root
uniqueness constraint. The singular move reader and `has_order_moved` consider
only rows with a linked replacement; pending intent uses the dedicated pending
reader and remains visible in plural audit history.

### `stealth_order_moves`
Move-revealed audit table for stealth orders.

### `fill_ledger`

Append-only authoritative REST fill entries. `exchange_entry_id` is unique and
is the idempotency identity. Each row also retains exchange trade/order IDs,
internal placement/root `client_order_id` values, exact size/price/signed
commission, trade and sequence timestamps, liquidity indicator, sizing mode,
and raw REST payload. Negative commission represents a realized rebate and is
retained exactly. A populated legacy synthetic schema is rejected rather than
migrated; an existing exact-ledger schema is forward-migrated by dropping only
the former `fill_ledger_fees_check`, without rewriting rows.

### `order_event_stream`
Normalized event timeline across placement, status changes, triggers, and hooks.

### `order_execution_state`

One row per accepted placement. It freezes internal/root/exchange identity,
product, side, and original intended size; stores the current REST-verified
`venue_accepted_size`, `venue_accepted_price`, and monotonic `venue_revision`;
stores provisional high-watermarks; and owns exact REST aggregate state, retry
scheduling, stable-pass evidence, quarantine reason, converged fill-set digest,
and terminal-effect acknowledgement. `ExecutionSyncStatus` and
`ExecutionEffectStatus` define the closed state vocabularies.

`ExecutionQuarantineContext` is a detached review snapshot joining that row to
the original parent intent, managed stealth owner and active placement,
authoritative local fill count, revision-audit count, and any filled terminal
decision. `ExecutionQuarantineReview` adds a fresh terminal Coinbase summary,
accepted edit evidence, and a SHA-256 review digest.
`ExecutionQuarantineResolution` is the idempotent transition result. These are
typed application/persistence contracts, not new tables.

`venue_accepted_price` is nullable. The first authenticated observation of an
externally created order initializes it only from the observation's actual
optional limit-price field, never from a parent average-price projection or an
invalid zero sentinel. A positive observed or REST-verified limit price may
populate it later. `NULL` is not accepted limit-price evidence, but it is the
final authoritative accepted-price state for the narrowly supported terminal,
externally created, base-sized market-order path. That path requires an exact
durable size match and base-sized fills and permits no market-term revision.

For Hotpoint placements this row is committed atomically with its
`order_parent` root after explicit exchange acceptance; the exchange ID is then
the only identifier eligible for decay cancellation at Coinbase.

### `order_venue_revision_audit`

Append-only evidence for accepted Coinbase venue revisions. The ordinary path
permits only externally created orders. The narrow operator-reviewed internal
price-edit recovery also writes here after fresh digest-bound terminal proof;
its `raw_revision_json` is an evidence envelope tagged
`OPERATOR_REVIEWED_INTERNAL_PRICE_EDIT`, containing the review/venue/fill
digests, accepted edit object, review time, and authoritative terminal summary.
Each `(client_order_id, venue_revision)` records prior/current size and price,
exchange `order_id`, Coinbase `replace_accept_timestamp`, and an idempotent
evidence digest. It never replaces original strategy intent.

### `order_observation_audit`

Immutable raw provisional evidence from user updates, snapshots, accepted
placement, or REST reconciliation. Authenticated envelope generation and
sequence form a partial unique identity. A finite signed `total_fees` value is
retained as observation evidence but is never realized-fee authority. These
rows never become fills.

## Analytics Support Tables

### `market_tick`
Best-effort downsampled ticker persistence (normally no more than one submitted
row per public-source/execution-target route per second).
`DatabaseMarketDataPersistenceAdapter` owns its lazy DDL, conditional legacy
migration, and independent row/retention transactions; bounded recorder
backpressure may intentionally omit telemetry during an outage. `product_id`
retains the Coinbase public ticker source. Nullable `trading_product_id` freezes
the execution target selected by the route at observation time; all new rows
populate it, while legacy rows remain null and replay under their source ID
rather than being relabeled through current configuration. `price`, `best_bid`,
and `best_ask` use unconstrained PostgreSQL `NUMERIC`. Existing fixed-scale
columns are widened on first storage preparation, but values rounded by an
earlier write cannot be reconstructed. Storage preparation uses a short-lived
connection separate from the shared order cursor. Inserts, retention, and
history reads share that one locked lazy-preparation path, including the first
warm read against a fresh database. `ts` remains a naive UTC `TIMESTAMP`;
history and retention SQL convert current time to naive UTC before comparing
cutoffs. Non-finite prices and timestamps are rejected before
persistence; invalid optional quotes are stored as null, and a positive finite
crossed pair stores both optional quote columns as null. Warm metrics and
lifecycle audit correlation use `trading_product_id` when present.

### `market_candle_1m`
Optional archival 1-minute Coinbase OHLC/volume telemetry retained for future
analysis. There is currently no runtime reader. The reset-owned operator
backfill owns its lazy DDL and exact-decimal upserts through one explicit
database-bound store. OHLC and volume use unconstrained PostgreSQL `NUMERIC`;
storage preparation widens the former fixed-scale columns but cannot restore
precision discarded by an older write.

## API Payload Shapes in Active Use

### Coinbase create order response (wrapped)
`CoinbaseRestClient.place_limit_order` returns SDK response dict with:
- `success`
- `success_response` (`order_id`, `client_order_id`, `product_id`, `side`)
- optional `failure_reason` / `error_response`

### Dashboard state broadcast
`state_update` payload:
- `type: "state_update"`
- `data: engine_state`
- `timestamp`

### Stealth create/import payload
`create_stealth_order` and active-stealth import payloads can include:
- `anchor_repricing_policy`
- `sizing_strategy`

Active export retains persisted field names such as `anchor_repricing_policy_json`;
import maps that field to `anchor_repricing_policy`. The create handler also
accepts `reveal_pricing_policy` and `follow_up_reveal_direction`.

## ID Model Summary

- Internal key: `client_order_id`
- Exchange key: `order_id`
- Exact fill idempotency key: `exchange_entry_id`

See `ORDER_ID_HANDLING.md` for strict usage rules.

---

Last reconciled with checkout: 2026-11-28
