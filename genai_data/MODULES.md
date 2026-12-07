# Modules Reference

Reconciled with the `prod` checkout on 2026-12-03. Current source and tests
remain the evidence for runtime behavior.

This file maps current code ownership by module.
Use it to find the single canonical behavior path before editing.

## Quick Lookup by Task

- Engine lifecycle and order processing: `core/order_engine.py`
- Authenticated feed sequencing and dispatch: `core/user_feed_processor.py`
- Stealth order lifecycle/repricing/rearm/Rehide/cancel/move: `core/stealth_order_manager.py`
- Runtime pause/resume/drain state: `core/runtime_controller.py`
- Exchange-vs-local reconciliation: `core/startup_reconciler.py`, `core/periodic_reconciler.py`
- Parent/child and stealth DB definitions/persistence: `database/order.py`
- Automated release/runtime deployment entry points:
  `scripts/validate_release.sh`, `scripts/deploy_runtime.sh`
- Reference-host performance budget/evaluator/deployment gate:
  `scripts/performance_budgets.json`, `scripts/performance_gate.py`,
  `scripts/run_performance_gate.sh`
- Operator-console bootstrap, validation/build, and asset verification:
  `scripts/operator_console.sh`
- Guarded database-only deployment entry point:
  `scripts/bootstrap_runtime_database.sh`
- Runtime schema/state/reset orchestration: `database/schema.py`
- Dashboard request handlers/state broadcast: `dashboard_server.py`
- Operator-console production asset verification and same-listener HTTP
  delivery: `operator_api/static_assets.py`
- Transport-neutral operator commands and lifecycle guards:
  `core/execution_core.py`
- Legacy Python order compatibility adapter: `order.py`, composed by `main.py`
- Execution persistence, projection, and hook capability contracts:
  `core/execution_ports.py`
- Coinbase WebSocket factory and close-exception adapter:
  `external/coinbase_websocket.py`, composed by `external/runtime.py`
- Concrete execution persistence adapter: `database/execution_persistence.py`
- Authoritative REST execution reconciliation and exact fill reads:
  `business/execution_reconciliation.py`, `business/fill_ledger.py`
  (including the fail-closed terminal external base-sized market-order
  exception; externally created fills remain accounting-only)
- Hotpoint detection, rate limiting, placement, and decay:
  `business/hotpoint_detector.py`, `business/hotpoint_rate_limiter.py`,
  `business/hotpoint_placer.py`, `business/hotpoint_decay_sweeper.py`
- Durable execution/observation persistence:
  `database/execution_persistence.py`, `database/order.py`
- Size/profit/price calculation helpers: `calculation/*`
- Cross-venue signal aggregation: `market_intel/*`
- Enforced module zones and architectural debt budget:
  `module_boundaries.toml`, explained by `genai_data/MODULE_DEPENDENCIES.md`

## Dependency Ownership Contract

`module_boundaries.toml` is the executable ownership map for supported runtime
modules. It classifies individual modules rather than treating directories as
layers, because `core/` and `business/` currently mix multiple architectural
roles. The regression contract freezes reverse-zone import edges, actual import
cycles, broad/untyped injected capability surfaces, and dependency-obscuring
reflection. Later modular-monolith work must reduce those exact debt sets while
preserving one behavior path and the current lifecycle owner.

The checker does not import application modules. `configuration.py` is now
passive as well, but source-only inspection keeps the architecture gate
independent of environment, database, and exchange availability. The checker
does not claim to prove arbitrary runtime aliases or callbacks; new
cross-component collaboration must use a narrow annotated protocol or facade.
See `MODULE_DEPENDENCIES.md` for the zone matrix and limits.

## Root Entry Points

### `main.py`
Bootstraps:
- one immutable settings snapshot, authenticated REST adapter, and
  credential-configured WebSocket client factory
- one shared `core.orderbook.OrderBook` product/position/runtime-state owner
- one explicit market metrics tracker, bounded tick recorder, and market-data
  persistence adapter; the operator projection receives only the tracker
  snapshot reader
- explicit REST, metadata, product-resolution, and position readers for
  execution, dashboard, and reconciliation consumers
- one verified operator static-assets adapter, one instance-owned operator
  projection store, and one instance-owned operator WebSocket transport;
  execution and market-data owners receive only the narrow dashboard execution
  projection sink
- the shared private-WebSocket, fill, and placement hook registries
- initial non-admitting runtime state and default-on startup-pause latch
- stealth bridge
- order engine
- ordered runtime stop hooks and lock-free signal intent before hydration
- passive stealth hydration before dashboard exposure
- fail-fast production-console verification and operator-listener bind while
  admission remains `STARTING`
- startup reconciliation
- periodic reconciler
- post-worker readiness publication
- canonical runtime drain followed by operator transport stop/join

It deliberately does not create or migrate the full database schema. Normal
deployment enters through `scripts/deploy_runtime.sh`, which validates the
release, runs the fixed reference-host performance gate, bootstraps the
explicitly selected fresh or populated-existing trading database, launches
this module paused, and verifies both operator WebSocket and built-console
health while remaining attached to the process.

### `order.py`
Retained Python compatibility adapter for declarative spans and the legacy
`create_limit_order_span()` response shape. `main.py` installs the same
`ExecutionCore` used by the dashboard plus a narrow detached product-metadata
reader used only for optional price camouflage. All originating work therefore
crosses the shared atomic `application_command` admission boundary exactly
once. The module retains no bridge, manager, persistence, or exchange
capability and is not a standalone process entrypoint.

### `operator_projection.py`
Instance-owned, bounded read-presentation state composed by `main.py`. It
retains direct order, position, engine-status, and log projections, but it does
not retain stealth orders or market metrics. Those are read fresh through the
typed `ExecutionCore` query and market-metrics reader for every snapshot. The
runtime product catalog is copied into the store once from the startup-selected
live-or-fallback catalog. This module owns no lifecycle, persistence, exchange,
transport session, or fanout behavior.

### `dashboard_server.py`
WebSocket adapter for correlated operator JSON-RPC commands and named state
notifications. It owns explicit method dispatch for the two supported browser
UIs and the deployment healthcheck; framing and schema validation live in
`operator_api/`. Every handler result is validated against its originating
method after JSON normalization and before success emission; a contract defect
becomes one correlated indeterminate internal error rather than an untyped
success. Once that error is sent, the adapter still attempts each projection
requested by the completed handler; those attempts are independent and best
effort.
New connections remain outside all notification fanout until their bootstrap
success is on the wire, then receive targeted runtime and stealth catch-up
projections. Correlated administrative reads remain available while barred.
It is an embedded transport, not a process composition root: `main.py`
constructs one `OperatorWebSocketTransport` from the listener settings,
publish interval, `ExecutionCore`, `OperatorProjectionStore`, and a required
`OperatorStaticAssets` adapter. The same listener serves ordinary HTTP through
that adapter and preserves WebSocket upgrades for JSON-RPC. The instance owns
its event loop, retained daemon thread, listener, client/bootstrap sets,
state/ticker fanout coordination, spread window, and periodic publication
tasks. Missing/invalid production assets or listener bind failure aborts
startup. Bootstrap, list,
export, catch-up, requested, runtime, and periodic stealth publications share
the same fresh owner-read path; the 30-second task is only a safety publication
cadence. Every mutation and runtime lifecycle operation is parsed into an
explicit typed facade command. The transport retains no orderbook, bridge,
manager, database, or runtime-controller capability and does not perform a
check-then-act admission precheck.
`DashboardExecutionProjectionSink` updates the composed store for order,
position, engine-status, and log publications and retains the established
ticker/spread scheduling; the wrapper exposes no command, session, or transport
lifecycle capability and adds no second stealth projection path. The transport
is deliberately not an ordinary runtime stop hook: operator wind-down commands
remain reachable through `DRAINING`. After `RuntimeController` publishes
`STOPPED`, `main.py` gives active RPCs a bounded response window, closes the
listener/tasks, and joins the thread. Direct script execution exits with
canonical entrypoint guidance. `main()` owns environment resolution and passes
the host and port explicitly. See `CONFIGURATION.md` for listener and
independent client endpoint settings.

### `operator_api/`
Transport-only JSON-RPC framing. `protocol.py` validates canonical caller UUID
IDs, method-specific object params and results, one-request envelopes, and
serializes success, structured error, and server-notification envelopes.
Notification validators support regression and future client-boundary checks
without running on every Python ticker publication. `schema.json` is the
committed Draft 2020-12 contract consumed by Python and by the deterministic
TypeScript declaration generator. `static_assets.py` verifies the Vite
manifest, index, and referenced production assets, then owns safe ordinary-HTTP
responses and `/healthz` on the existing operator listener. It ignores
WebSocket upgrades and owns no lifecycle, persistence, exchange, or admission
behavior.

### `operator_console/`
Sole supported browser operator client, implemented through Stage 6B.
`src/protocol/contracts.ts` derives request/result/notification types from the
tracked generated declarations; `src/protocol/generated/operator-api.ts` is
reproducibly compiled from `operator_api/schema.json`. `src/protocol/session.ts`
owns one same-origin, bootstrap-gated JSON-RPC session, correlated reads,
visible protocol failures, health polling, mutation-outcome classification,
strict result/identity validation, and bounded reconnect without automatic
request replay. `src/console-state.ts` owns bounded projections;
`src/view-model.ts` owns flat root/child family navigation and execution
evidence; `src/view.ts` owns the coalesced responsive presentation.
`strategy-composer.ts` and its view own immutable reviewed single/span creation.
`strategy-interventions.ts` and its view own projection-gated immutable reviews
for per-order Cancel, Rehide, reprice-now, and move-revealed commands. They do
not optimistically mutate projections or replay an unknown command.
`strategy-maintenance.ts` and its view independently review original-root
future target movement, future replacement ceiling, and price-condition edits;
they use `client_order_id`, preserve root ownership, and remain available only
in live `RUNNING` or `PAUSED` state. `strategy-backup.ts` and its view own
read-only lossless-v2 active-root export plus frozen-document v2/v1/legacy
import review, lossy-document warnings, bounded previews, and per-entry partial
outcomes. Import requires `RUNNING` admission and is never automatically
replayed after a sent or unknown outcome. The console also owns independently
reviewed runtime Resume, exact lifecycle-quarantine requeue, and guarded Clear
All cleanup. Pause and shutdown remain outside the browser console. The former
standalone HTML prototypes were retired after the Stage 6B parity cutover.

### `configuration.py`
Passive configuration model and loader. Importing it performs no environment,
file, network, or runtime-object construction. `load_runtime_settings()` reads
the environment and `products.json` only when called by `main()`. It also owns
the immutable `RuntimeSettings`, `ProductConfiguration`, and `Subscription`
snapshots plus atomic product-cache serialization. Product configuration owns
exact execution IDs, direct public-source routing, the operator spot default,
topology validation, and distinct public/private subscription product sets.

### `external/runtime.py`
Composition adapters for constructing the Coinbase REST wrapper and WebSocket
client factory and fetching startup product/position snapshots. Factory
construction opens no socket. The module owns exchange response validation but
does not retain process-global runtime state.

## `core/` (Engine and Domain State)

### `core/order_engine.py`
Primary runtime engine.
Responsibilities:
- single-owner authenticated WebSocket topology through an injected private
  client builder and shared mechanical connection runner; authenticated
  payloads are delegated to `UserFeedProcessor`
- one-query flat parent/child hydration with disjoint root/child maps, direct-root
  validation, and last-known-good retention on invalid snapshots
- atomic exact-placement plus durable execution-owner status projection, with
  lineage/self-ownership guards and accepted-index cross-checking; failed guards
  pause and suppress origination without suppressing compatibility observation/audit ingest
- durable first-decision handling for filled/cancelled terminal paths, with
  exact replay and post-commit cache hydration
- provisional observation ingestion and exact REST reconciliation dispatch
- separation of original strategy terms from REST-verified current venue terms
- terminal external base-sized market convergence with nullable accepted price,
  strict ownership/size/fill-shape checks, and no external-fill automation
- ownership classification (`local`, `external`, `unknown`)
- order/position/status/log publication through an injected execution
  projection sink
- atomic RuntimeController admission for worker-originated hotpoint placement
- one-shot DB/REST preparation outside the lifecycle lock, bounded worker
  publication serialized against cooperative stop, and partial-start cleanup
  before readiness
- lifecycle-consistent dashboard status publication and per-worker websocket
  disconnect ownership
- explicit `EXPIRED` terminal cleanup without filled/cancelled replacement
  handlers, plus order/position failure isolation inside mixed user events
- startup-conditional early drain quiesce, preserving fully started fill/event
  workers until stealth bridge shutdown precedes full engine cleanup

The engine requires a private WebSocket client builder and mechanical
connection runner and receives WebSocket, fill, and placement hook
capabilities explicitly. It owns private generation/reconnect/backoff but
receives a fresh client for each reconnect and stores no exchange credentials.
Repeated failures before a LIVE generation use bounded exponential backoff and
open a pause circuit before continuing capped half-open attempts.
A deliberately isolated constructor gets stateless hook/projection no-ops; the
supported `main.py` runtime injects the existing shared registries. The engine
no longer imports dashboard, market-data, integration registry, external
adapter, Coinbase SDK, or database modules.

### `core/execution_core.py`
Transport-neutral application facade composed once by `main.py`. It exposes
detached stealth queries, runtime status/control, typed originating commands,
typed strategy-maintenance commands, and typed wind-down commands. Originating
work uses one atomic `application_command` admission registration and requires
`RUNNING`; maintenance uses `application_maintenance` and accepts `RUNNING` or
`PAUSED`; cancel and guarded cleanup use `application_wind_down` and may start
until the runtime reaches `STOPPED`. Single/import/span origination also
requires membership in the immutable configured execution-product set, so a
public ticker alias cannot become an order instrument. It owns no domain
lifecycle, persistence, exchange client, transport session, or database
transaction.

### `core/execution_ports.py`
Consumer-owned structural protocols for execution persistence, the projection
sink, three hook capabilities, lifecycle delivery, private WebSocket client
construction, and the shared mechanical connection call shape.
`WebSocketClientBuilder`,
`WebSocketConnectionRunner`, `EngineParentPersistence`,
`ExecutionReconciliationPersistence`, `HotpointPersistence`, and
`TerminalFollowUpPersistence` are required engine dependencies.
`StealthOrderPersistence`, `StealthParentPersistence`, and
`TerminalFollowUpPersistence` are required manager dependencies.
The retained
stateless no-op implementations apply only to hooks/projections for headless
tests or deliberately isolated embedding. These ports define only the member
surface and do not change callback ordering, locking, transactions, or
exception policy.

### `core/user_feed_processor.py`
Instance-owned authenticated WebSocket pipeline.
Responsibilities:
- connection-generation and sequence fencing with fail-closed reconnect
- phase-change publication to the runtime-owned private-feed interlock
- bounded current-process desynchronization diagnostics retained across
  successful connection generations
- paginated snapshot accumulation and ordered private-envelope reduction
- old-generation lifecycle draining and stale-generation rejection
- atomic bounded admission to per-`client_order_id` FIFO lanes
- coherent feed, queue, dispatcher, bootstrap, and inflight metrics

The processor calls `OrderEngine` for order/position lifecycle behavior; it
does not own trading policy, persistence, or exchange placement.

### `core/stealth_order_manager.py`
Stealth order state machine.
Responsibilities:
- create/load/update stealth orders
- condition evaluation and reveal gating
- reveal execution plan generation and profitability checks
- anchor repricing policy/state normalization and application
- same-order zero-fill rearm for revealed repricing and manual Rehide
- durable operator stop and exchange withdrawal confirmation
- guarded settled-state cleanup that refuses unresolved local or exchange
  exposure
- original-root target, replacement-ceiling, and price-condition strategy
  edits; target and replacement edits affect future planning without rewriting
  committed child execution units, fills, or replacement counters
- root-strategy resolution and normalized child-intent construction for the
  atomic terminal-follow-up persistence owner
- move-revealed cancel-and-replace flow
- caller-owned atomic canonical-state and immutable lifecycle-outbox commits
  for creation, condition, hydration, placement, execution, cancellation,
  rearm, containment, and terminal-child transitions
- authoritative condition state transitions, including continuous price/spread
  hold reset and every condition type's `PENDING`/`TRIGGERED` commitment, with
  rollback/pause before lifecycle publication if a transition cannot be
  persisted
- thread-safe defensive market snapshots and post-persistence schedule
  invalidation notifications
- serialization and hydration across required typed stealth-state and
  parent-row persistence capabilities, including fail-closed object validation
  for persisted reveal-history entries; this module contains no SQL, database
  import, or raw database-client capability

Boundary rule: this module owns stealth lifecycle truth. Any change that makes a revealed stealth order no longer revealed must account for the live exchange placement through the existing cancel/move/reprice/reconcile paths before changing local state.

### `core/runtime_controller.py`
Runtime lifecycle gate.
Responsibilities:
- state transitions (`STARTING`, `RUNNING`, transitional `PAUSING`, `PAUSED`,
  `DRAINING`, `STOPPED`)
- sticky pause requests during startup and sole readiness completion
- admission checks for originating work
- typed reason-owned admission interlocks independent of lifecycle state
- inflight tracking for graceful drain
- one `application_command` category for atomic facade admission and drain
  accounting
- one `application_maintenance` category atomically admitted only in `RUNNING`
  or `PAUSED`
- one `application_wind_down` category for cancel/cleanup work through
  `DRAINING`, with terminal registration closed at `STOPPED`
- atomic admission plus inflight registration for scheduler-owned reveal and
  anchor work
- ownership of the asynchronous operator-requested drain worker and its
  synchronous start-failure fallback
- atomic register/start for bounded startup components
- lock-free signal shutdown intent and shared terminal state/inflight boundary
- single-owner subsystem stop-hook orchestration and tracked immediate
  late-hook stop before terminal publication

### `core/startup_reconciler.py`
Read-only exchange-open/local-status drift classification.
Responsibilities:
- open-order drift classification
- consume one narrow injected local order-status reader; no database import,
  SQL, writer, or connection lifecycle
- distinguish an explicit empty exchange order list from unavailable/malformed
  REST data, exhaust cursor pagination, and propagate failed local reads as an
  unavailable reconciliation
- emit a report only; startup and periodic owned contradictions are routed by
  composition into authoritative exact-execution commands, while unknown
  exchange orders remain report-only

### `core/periodic_reconciler.py`
Background deep-audit loop around the same injected REST and local-status
readers. It owns cadence/thread shutdown but no repair or persistence authority.

### `core/orderbook.py`
Sole thread-safe runtime `OrderBook` implementation. It owns the installed
product catalog, ticker-to-trading mapping, positions, parent/child caches,
claim ledgers, and the retained legacy property surface. Product metadata and
symbol resolution are instance readers injected into consumers; there is no
`configuration.OrderBook` shim or process-global metadata authority.

### `core/models.py`
Typed models and planning dataclasses.
Includes:
- `Order`, `Product`, `Position`, `Wallet`
- `RevealExecutionPlan`, `StealthMovePlan`, `StealthMoveResult`
- `RepricingPolicy`
- typed dicts (`MarketData`, `RepricingState`)

### `core/market_continuity.py`
Immutable shared continuity evidence. `MarketContinuityBoundary` validates that
exact per-product discard counts appear only with local FIFO-loss causes and
that aggregate duration/count evidence appears only with the aggregate blind-
interval cause. Merging preserves cause order, sums exact counts and interval
counts, retains the longest blind duration, and never manufactures an exchange
event count.

### `core/enums.py`
Canonical enum source for statuses, policies, lifecycle events, channels,
continuity causes, and runtime states.

### `core/constants.py`
Shared constants and fee helpers (`get_derivatives_per_side_fee`,
`DEFAULT_MAX_ORDER_REPLACEMENT`, etc.). The fee helper is the canonical fixed
CDE per-contract-side resolver: settlement-confirmed BIP/default `$0.12`, with
the legacy full-size BTI/ETI/SLC/XRL `$0.27` behavior explicitly unchanged.

### `core/exceptions.py`
Custom exception hierarchy across order, stealth, DB, WS, and API domains.

## `bridges/` (Subsystem Adapters)

### `bridges/event_bridge.py`
Compatibility wrapper around atomic claim-and-mark event deduplication. The
legacy general-purpose `EventProcessor` remains available to this wrapper, but
canonical public ingestion uses its market-data-owned short-window correlator.

### `bridges/stealth_order_bridge.py`
Coordinates `StealthOrderManager` with `OrderEngine`.
Responsibilities:
- strict hydration followed by separately gated decision activation after
  startup reconciliation
- product-scoped ordered ticker-event evaluation and per-order deadline routing
- continuous-hold confirmation only from ordered websocket evidence, including
  reset-on-evaluation-error and terminal latching if reset persistence fails
- committed reveal admission retries and compatibility-only condition rechecks
  at 100ms where required
- stealth persistence reconciliation loop (~30s), discovering durable active
  IDs through the manager-owned query rather than a raw-client reach-through
- market data forwarding at the front of ticker handling
- finite nonnegative ticker snapshot normalization for direct and compatibility
  callers, using zero as unavailable without admitting `NaN` or infinity;
  crossed positive finite bid/ask pairs also become one unavailable quote
- UTC-normalized Coinbase ticker event-time preservation with host-time fallback
- ingress-monotonic anchor eligibility retained through ticker queue recovery
- anchor deadline handoff to the next live ticker, with generation claims before
  invoking the canonical manager reprice path; active and worker-captured
  deadlines use the same atomic claim, with per-SID admission rechecks, atomic
  RuntimeController admission/inflight registration, and due-work retention or
  rebuilding across pause/drain
- per-SID action ownership across complete root/follow-up creation, scheduling,
  reveal/reprice/cancel, condition reset/edit, websocket exchange-ID
  enrichment, and terminal execution updates
- deterministic multi-SID locking for root price-condition edits, with child
  membership stabilized under the manager creation lock before mutation
- accepted-placement ownership indexing before fallible local finalization and
  restoration from persisted accepted reveal events during hydration
- self-ownership persistence for every logical stealth row and SID ownership on
  each distinct reveal/move placement before its REST attempt
- declarative span coordination: deterministic all-SID lock acquisition,
  idempotent existing-rung verification, stop-on-first-failure materialization,
  and explicit success/partial/error results through the canonical single-order
  creation path; canonical parent-row verification is supplied through the
  required `SpanParentOrderReader` capability
- terminal fail-closed scheduler stop/readiness clear on worker or schedule
  failure; one diagnostic is logged and an unsafe later resume is paused again
- reveal orchestration; accepted reveal-history persistence remains owned by
  `StealthOrderManager`

Operator transports do not call the bridge or manager directly. Each supported
operation has one explicit `ExecutionCore` method and, where orchestration is
needed, one explicit bridge method. Manual move, Rehide, cancel, cleanup, and
strategy edits follow that path; per-order locking remains in the bridge while
application admission is owned by `ExecutionCore`.

### `bridges/stealth_event_deadline_scheduler.py`
Manager/DB/REST-independent scheduling primitive. Owns one condition-protected
bounded market FIFO and one monotonic deadline heap keyed by
`(stealth_order_id, StealthWakePurpose, generation)`. Reschedule/invalidate
advances the generation; captured stale work must recheck ownership before it
can act. Due deadlines have priority over the bounded one-event-at-a-time
market dispatch. A live ticker may atomically claim a due active or
worker-captured anchor wake from this same heap; this is not a parallel timer.
Overflow recovery remains within the configured queue bound by using one
typed aggregate continuity boundary. It sums exact per-product local loss
counts while retaining unknown-count feed-blindness evidence through repeated
recovery. The event's intrinsic snapshot flag, not its opaque payload,
identifies a retained ticker. The heap is disposable derived state, never
lifecycle truth.

## `business/` (Business Logic)

- `business/stealth_order_span.py`: side-effect-free declarative span planning,
  product-grid normalization, exact rung allocation, deterministic
  `client_order_id` derivation, flat hierarchy construction, and per-rung
  reveal/anchor policy materialization.

### Fill and Reconciliation
- `business/execution_reconciliation.py`: coalesced exact REST work. It brackets
  fully paginated List Fills with two Get Order reads, validates aggregate and
  fill identity/completeness, accepts finite signed commission only when the
  stable signed order aggregate matches the exact fill sum, records durable
  retry/quarantine state, requires two stable terminal passes, and delivers
  effects only after commit.
- `business/fill_ledger.py`: read-only authoritative fill-ledger repository for
  lot/accounting consumers. Signed realized commission is preserved, including
  negative rebates. It consumes `FillLedgerReader` and contains no SQL.
- `business/order_event_stream.py`: synchronous best-effort publisher for the
  retained WebSocket-status, exact-fill, and placement extension hooks. It
  consumes `OrderEventStreamPersistence`, contains no database import, and is
  not a stealth lifecycle producer; durable lifecycle event-stream rows arrive
  through the outbox delivery transaction.
- `business/stealth_lifecycle_delivery.py`: owned in-process outbox dispatcher.
  It probes storage at startup, leases ordered batches, delegates atomic
  projection/acknowledgement, isolates retry or quarantine to one logical
  order lane, exposes detached health, and supports exact event requeue. One
  composition-owned coalescing signal can wake its existing claim loop after a
  producer commit; the code-owned one-second durable poll remains the fallback.
  It contains no SQL and does not produce lifecycle transitions.
- `database/execution_persistence.py`: concrete adapter for accepted execution
  identity, provisional observation merge/audit, exact fill commit, retry,
  quarantine, effect acknowledgement, and exact fill reads.

### Hotpoint
- `business/hotpoint_detector.py`: monotonic in-memory qualifying-fill windows
  and bucket trigger events.
- `business/hotpoint_rate_limiter.py`: per-product/side/bucket placement cap.
  Runtime and restart-hydrated placement timestamps use Unix epoch seconds.
- `business/hotpoint_placer.py`: runtime-admitted GTC placement followed by
  required atomic local finalization. Confirmed exchange acceptance plus local
  failure consumes the slot, requests pause, and is never resubmitted.
- `business/hotpoint_decay_sweeper.py`: typed cooled-bucket candidate scanning;
  exchange cancellation receives the exchange ID and never the internal ID.
- `business/cancellation_response.py`: shared requested/rejected/indeterminate
  cancellation-response classifier. It does not establish terminal status.

### Order Lifecycle and Strategy
- `business/event_processor.py`
- `business/move_manager.py`: cancelled-parent move lifecycle. It consumes
  required `CancelledOrderMovePersistence`; automatic pending completion uses
  one exact-row atomic finalizer, while manual moves require a durable canonical
  command UUID and normalized-request fingerprint. Both completion paths lock
  the original parent row; exact manual retries replay their committed IDs,
  changed-payload reuse conflicts, and only one different command for a root
  can win. Completed history remains plural, completed-only point reads stay
  distinct from pending intent reads, and sequential premarking rejects existing
  completed history. Concrete database delegation stays in
  `database/execution_persistence.py`.

The unused parallel `ConditionalExecutionWrapper` and its
`OrderInterceptionLayer` were retired in Execution Core stage 5.4A. Active
conditional behavior is expressed by managed stealth reveal conditions rather
than a second order lifecycle.

### Stealth and Profitability
- `business/stealth_condition_evaluator.py`
- `business/stealth_reveal_strategy.py`
- `business/profit_threshold_engine.py`
- `business/position_lot.py`
- `business/lot_builder.py`

Follow-up price retreat is a `RepricingPolicy` helper applied to new children.
It is distinct from moving existing hidden orders after a same-side fill; the
latter subsystem and cancel/re-entry distance policy are absent here.

### Telemetry and Metrics
- `business/public_market_data.py`: instance-owned public connection fan-out,
  process-lifetime fresh-client retry with capped backoff, parsing,
  short-window cross-replica correlation, bounded ingress/recovery,
  aggregate blind-interval detection, typed continuity handoff, latest ticker
  state, pre-queue structural admission with ordered unknown-count recovery,
  field-level finite numeric and pair-level quote-coherence admission before
  ordered strategy/projection effects, telemetry, metrics, fixed diagnostic
  counters, and lifecycle
- `business/public_event_correlator.py`: lock-protected, 250 ms
  channel-plus-raw-JSON occurrence cohorts keyed by connection generation,
  including non-mapping structure faults; bounded and fail-open with detached
  diagnostic counters
- `business/public_feed_health.py`: fixed-size, lock-protected public replica
  generations, passive sequence/heartbeat anomaly evidence, monotonic
  age/staleness, and detached diagnostic snapshots; it has no admission,
  reconnect, continuity-boundary, or strategy authority
- `business/market_continuity.py`: fixed-size aggregate union-liveness tracker;
  after arming, a recovered gap greater than three seconds produces truthful
  unknown-count evidence without reusing per-replica counter diagnostics; its
  freshness clock also drives the narrow public-data strategy gate
- `business/market_data_ports.py`: narrow public WebSocket,
  strategy/projection, and persistence contracts owned by market-data consumers
- `business/market_tick_recorder.py`: instance-owned per-source/target throttle,
  bounded non-blocking submission queue, persistence/retention workers, and
  detached health counters; each row retains both public source and execution
  target, non-finite time/price evidence is rejected, and invalid optional
  quotes or crossed pairs are omitted before queue admission
- `business/market_metrics.py`: instance-owned rolling minute buckets,
  timestamp-monotonic latest marker, finite-value admission, and injected
  best-effort history replay

### Lot/Position Models
- `business/position_lot.py`, `business/lot_builder.py`, `business/lot_config.py`

## `calculation/` (Pure or Mostly-Pure Calculation Helpers)

- `calculation/resolver.py`: normalize product type, resolve sizes/sides/counters.
- `calculation/formatter.py`: legacy-tolerant `safe_float`, additive
  Boolean/non-finite/overflow-rejecting `safe_finite_float`, coherent positive
  bid/ask spread derivation through `safe_bid_ask_spread`, and increment
  quantization/formatting.
- `calculation/size_validation.py`: size quantize + minimum checks.
- `calculation/profit_validator.py`: profitability checks with product-type and fee context.
- `calculation/fee_manager.py`: owns separate immutable SPOT/CBE and
  FUTURE/EXPIRING/FCM transaction-summary caches, atomic public fee quotes,
  maker selection only for `post_only=True`, taker selection otherwise, and
  adaptive regime multipliers. Finite signed maker schedules remain raw quote
  telemetry; taker schedules remain finite and nonnegative. Prospective
  validation floors the selected rate at zero before applying product/regime
  cushions, so it never credits an unrealized rebate. Explicit product-type
  hints and canonical product-id resolution select the same schedule and
  multiplier within each quote. Non-finite volume updates are ignored so they
  cannot replace last-known-good EWMA state.
- `calculation/price_camouflage.py`: deterministic round-number price nudging.

## `database/` (Schema and SQL Helpers)

### `database/database.py`
`PostgresDB` connection manager with serialized cursor access.

### `database/order.py`
Canonical table definitions, idempotent forward migrations, and write/read
functions for core trading tables. It owns the non-cascading
`stealth_lifecycle_outbox`, internal caller-cursor insert primitive, ordered
lease/retry/quarantine operations, atomic idempotent projection and
acknowledgement transaction, health query, exact requeue, and pending-evidence
cleanup guard. Lifecycle history and eligible snapshots are non-cascading
retained projections; secondary reveal history retains its best-effort cascade.
No public auto-commit append path exists.

### `database/execution_persistence.py`
Concrete structural adapter composed by `main.py`. Its span parent-row,
fill-ledger, event-audit, cancelled-move, stealth-state, stealth-parent, and
terminal-follow-up methods, plus strict typed Hotpoint reads, delegate to
canonical `database.order` functions with one explicit client and add no SQL,
lock, or transaction scope. Canonical helpers own both the atomic terminal
child/lineage/cancellation-count/decision transaction and the atomic accepted
Hotpoint root/execution-identity transaction. Event-stream storage
initialization retains its five existing helper calls and partial-failure
behavior. Approved persistence ports extend this one adapter rather than
introduce parallel implementations. Stage 9.2D adds lifecycle delivery
delegation here; the adapter still adds no SQL or transaction scope. Stage
10.4 adds one optional consumer-owned wake capability: after an existing
helper returns from a commit that created lifecycle outbox work, the adapter
notifies the existing dispatcher. Notification is best-effort, coalescing, and
suppressed on failure so it cannot change committed producer truth.

### `database/market_data_persistence.py`
Concrete `market_tick` adapter composed by `main.py`. It owns lazy table/index
DDL, additive nullable `trading_product_id`, conditional removal of legacy
fixed numeric typmods, per-row inserts, retention deletes, and legacy-compatible
startup history SELECTs. Lazy storage preparation and history replay each use
and close a short-lived independent client, so a schema lock wait or multi-day
read cannot occupy the execution client's cursor lock. Live row writes and
retention retain the shared runtime database client's serialized transaction
lock. Every insert, retention delete, and history read first enters the same
adapter-owned preparation lock; the first warm read on a fresh database cannot
race the retention worker's table creation.

### `database/schema.py`
Single ordered additive bootstrap for all required runtime trading tables.
It also owns shared deployment-table inspection, explicit fresh/existing-state
verification, and required-table verification. Existing mode requires the full
canonical set plus nonempty state; the guarded launcher compares exact table
counts before and after the additive bootstrap. Guarded deployment, isolated
test provisioning, and destructive reset recreation use this path so
initializer coverage cannot drift between entry points. The lifecycle outbox
and delivery metadata are therefore provisioned everywhere; runtime lifecycle
producers atomically enqueue transition evidence through the existing
execution-persistence adapter.

### `scripts/validate_release.sh`
Read-only release gate for a clean worktree. Runs the canonical locked
operator-console validation/build, complete local non-external Python suite,
graph check, and final Git/diff checks without contacting Coinbase or the
runtime database.

### `scripts/performance_budgets.json` and `scripts/performance_gate.py`
The versioned manifest owns the exact reference-host identity, three paired
promotion-evidence sessions, report/configuration/workload contracts, hard
offline/resource assertions, and fixed p95 budgets. The single data-driven
evaluator requires both existing `performance-baseline/v1` reports to match the
clean current commit and every manifest contract. It emits one bounded
`performance-gate/v1` decision and never retries a failed metric.

### `scripts/run_performance_gate.sh`
Deployment-only performance entry point. Requires a clean worktree, runs each
existing baseline launcher once, forces the isolated loopback database at port
`9876`, removes Coinbase and runtime-database variables from the child
environment, invokes the single evaluator, and retains only the three fixed
latest artifacts under `.local/performance-evidence/gate/`.

### `scripts/operator_console.sh`
Single frontend lifecycle entry point. `preflight` enforces exact Node/npm
versions; `bootstrap` installs the committed lockfile with ignored package
scripts; `validate` repeats that clean install, proves deterministic/current
schema-generated declarations, then runs lint, strict typecheck, unit tests,
the Vite production build, and production-asset verification; `verify` checks
the existing build without resolving packages. `setup.sh`, release validation,
and deployment call these modes rather than duplicating frontend command
sequences.

### `scripts/deploy_runtime.sh`
Foreground runtime deployment owner. Rejects disabled reconciliation and an
existing dashboard, runs release validation, runs the reference-host
performance gate, repeats production-asset verification, and only then performs
runtime-database bootstrap in the environment-selected mode. It forces paused
startup through `python -m main`, verifies stable `PAUSED` admin status and
built-console HTTP health, then waits on the engine for an external supervisor.

### `scripts/bootstrap_runtime_database.sh`
Operator-facing runtime schema deployment entry point. Requires explicit
`COINBASE_DB_*` values, validates connected database/user identity and exact
`DEPLOYMENT_DATABASE_MODE` (`fresh` by default or explicit `existing`), permits
only existing candle/tick telemetry, delegates schema work to
`database.schema`, and never starts the trading engine. Existing mode requires
all canonical tables, nonempty state, and unchanged required-table row counts.

### `scripts/runtime_healthcheck.py`
Correlated `v1.runtime.status` poller used by deployment. A healthy result requires
`PAUSED`, admission closed, no stop transition, zero in-flight work, lifecycle
delivery running with available storage, and zero quarantined lifecycle rows.

### `scripts/operator_console_healthcheck.py`
Read-only HTTP health verifier used by deployment and static-asset regression
coverage. It requires the console service identifier, `ok` status, a positive
manifest asset count, and the expected lowercase SHA-256 manifest digest.

### Market-data persistence helpers
- `database/market_candle_store.py`: explicit-database, exact-Decimal storage
  for the optional `market_candle_1m` archive. It creates or widens legacy
  numeric columns and performs idempotent per-chunk upserts; no runtime reader
  currently consumes this table.

## `external/` (Exchange and External Feed Clients)

- `external/coinbase_client.py`: Coinbase REST wrapper. Its
  `get_transaction_summary(product_type, contract_expiry_type, product_venue)`
  maps canonical enums to the real
  `/api/v3/brokerage/transaction_summary` query parameters. All wrapper-owned
  read methods share one exclusive admission controller. It serializes calls,
  consumes successful-response remaining/reset headers, spaces headerless
  responses conservatively, and admits one recovery probe after a bounded
  HTTP-429 cooldown. Order-placement and cancellation methods retain their
  separate mutation-specific policies.
- `external/coinbase_websocket.py`: Coinbase WebSocket wrapper and factory.
  It creates a fresh SDK client per call, owns public/private SDK retry policy,
  removes the SDK's duplicate console handler while preserving application-root
  propagation, and translates SDK close exceptions to
  `WebSocketConnectionError`.
- `external/websocket_connection.py`: one policy-free mechanical
  create/connect/subscribe/poll/disconnect runner injected into the public
  component and private engine owner.
- `external/binance_perp_ws.py`, `external/bybit_perp_ws.py`, `external/okx_swap_ws.py`: external venue feed clients.

## `genai_tools/` (Reviewed Operator Diagnostics)

- `genai_tools/check_live_fee_tier.py`: explicit-product, authenticated
  read-only current-schedule inspection. One synchronous public FeeManager
  refresh makes exactly the filtered SPOT/CBE and FUTURE/EXPIRING/FCM reads;
  allowlisted summary fields, immutable snapshots, maker/taker quotes, and the
  selected fixed CDE cost are emitted without a background thread.
- `genai_tools/lookup_order_fees.py`: explicit exchange-order, authenticated
  read-only historical evidence. Two stable Get Order reads bracket complete
  bounded List Fills pagination; exact Decimal aggregates and identity/terminal
  checks are emitted through a field allowlist. `client_order_id` is only an
  optional assertion, never the exchange lookup key.
- Operator Toolbox Safety Stages 1 and 2 remove 64 exact high-risk or
  unsupported mutation, import-active database, hard-coded incident,
  contract-invalid, broad-dump, redundant-report, broken-utility, and
  test-isolation-bypassing surfaces recorded in
  `design_specs/OPERATOR_TOOLBOX_SAFETY.md`. Stage 3B additionally retires
  three unsupported offline/network tools and the ladder-only historical
  artifacts. Stage 3C replaces four overlapping database probes with
  `audit_order_lifecycle.py`, whose explicit target, canonical submission
  mapping, flat-lineage findings, sanitized disclosure, allowlisted output, and
  repeatable-read/read-only transaction are covered without executing it
  against a database. It also resolves retained logical owner identities from
  flat `order_parent` execution ownership after ordinary stealth cleanup and
  accepts an absent canonical stealth row only when the latest durable outbox
  projection proves a terminal status. Stage 3D hardens the two fee candidates
  with inert imports, sanitized pre-client disclosure, public adapters,
  allowlisted output, and fake-client contracts. Stage 3E hardens the reset-owned candle
  backfill with a fixed request ceiling, explicit products and database target,
  completed-minute chunks, strict response validation, exact-decimal storage,
  per-chunk transactions, sanitized scope/results, and an inert dry run. The
  schema-version-2 `tool_capabilities.json` manifest and schema freeze the
  exact four reviewed-retained Python tools' source digests, capabilities,
  supported callers, mandatory pre-side-effect disclosure, and structurally
  empty observable debt without granting execution authority or claiming a
  sandbox.

## `integration/` (Runtime Adapters and Hook Registries)

- `integration/websocket_hooks.py`
- `integration/fill_event_hooks.py`
- `integration/order_placement_hooks.py`

Stealth lifecycle auditing is no longer an integration hook. Manager-owned
producers call narrow persistence capabilities that atomically mutate canonical
state and enqueue immutable evidence; the owned lifecycle dispatcher projects
that evidence after commit.

`main.py` is the only production lookup point for these process-global
registries. It injects their narrow capabilities into the manager and engine;
execution modules do not resolve the singletons themselves.

## `market_intel/` (Cross-Venue Intelligence)

- `market_intel/venues.py`: venue enum and product-symbol mapping.
- `market_intel/cross_venue_aggregator.py`: thread-safe ring-buffered signal aggregation.

## `websocket/`

- `websocket/on_message/user.py`: user websocket message processing helpers.
- `websocket/ticker.py`: ticker channel utilities.

## Tests by Domain

- Unit: `tests/unit/`
- Integration: `tests/integration/`
- Regression (release gate): `tests/regression/`
- End-to-end: `tests/e2e/`
- External API: `tests/external/`

---

Last reconciled with checkout: 2026-11-30
