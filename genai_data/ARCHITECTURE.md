# System Architecture

Reconciled with the `prod` checkout on 2026-12-03. Current source and tests
remain the evidence for runtime behavior.

## Overview

The runtime is centered on a single `OrderEngine` instance (`core/order_engine.py`) with supporting subsystems:

- `business/public_market_data.py` + `business/public_feed_health.py`: redundant
  public-feed lifecycle, parsing, deduplication, bounded ingress, ordered ticker
  effects, market telemetry, and passive per-replica health.
- `core/user_feed_processor.py`: authenticated connection-generation state,
  ordered envelope reduction, bounded keyed dispatch, and feed metrics.
- `dashboard_server.py` + `operator_api/`: versioned operator JSON-RPC
  transport, schema validation, explicit dispatch, state notifications, and
  verified same-listener production-console delivery. One composed transport
  instance owns the listener, sessions, fanout state, periodic tasks, event
  loop, and retained thread; one separately composed `OperatorStaticAssets`
  adapter owns ordinary HTTP responses.
- `bridges/stealth_order_bridge.py` +
  `bridges/stealth_event_deadline_scheduler.py`: ordered stealth condition
  evaluation, deadline scheduling, and reveal orchestration.
- `core/runtime_controller.py`: lifecycle admission gate and inflight drain coordinator.
- `core/execution_core.py`: typed in-process application boundary for runtime
  administration, detached execution queries, and atomic operator-originated
  strategy commands.
- `core/startup_reconciler.py` + `core/periodic_reconciler.py`: exchange-vs-local drift audits.
- `calculation/fee_manager.py`: dynamic maker/taker fee telemetry and adaptive factors.

`main.py` is the sole process composition root. `main()` loads the environment
and product-file settings; `build_application_runtime()` constructs one REST
adapter, one shared `OrderBook`, the public-market component, the
manager/bridge/engine graph, and the Execution Core, dashboard, persistence,
and reconciliation adapters. It also constructs the one operator transport and
retains sole ownership of its start/stop lifecycle. It resolves the three
existing WebSocket, fill, and placement hook registries once and injects the
same instances wherever they are consumed. It also installs one synchronous
dashboard projection sink in `OrderEngine`. Consumer modules receive narrow
REST, metadata, product-resolution, position, hook, projection, fill-ledger,
event-audit, stealth-state, lifecycle-delivery, or parent-row persistence
capabilities instead of importing concrete adapters or live objects from
configuration. The
composition root also installs graceful shutdown hooks. It assumes the database-only
`scripts/bootstrap_runtime_database.sh` step (normally composed by
`scripts/deploy_runtime.sh`) has already run the additive `database.schema`
implementation successfully and does not run full schema DDL during process
startup.

Execution Core exposes typed runtime status, pause, and resume operations plus
enum-filtered deep snapshots of active stealth state. Snapshot callers cannot
mutate authoritative nested order data through their result, but the snapshot
is not a transactionally coherent multi-order database view. Its six
originating methods cover single create, span, import, Rehide, manual reprice,
and revealed-order move. Each uses one atomic
`INFLIGHT_APPLICATION_COMMAND` admission/in-flight registration; the embedded
dashboard is an adapter over those methods. Cancellation, queries, and wind-down
remain available under their existing non-originating contracts. Lifecycle and
persistence mutations remain owned by the bridge, manager, and engine.

`core/execution_ports.py` owns the structural contracts for fill-ledger,
event-stream, cancelled-move, span-parent, stealth-state, stealth-parent, and
atomic lifecycle-producer persistence; order/position/status/log projections;
private WebSocket construction; fill and placement hooks; and lifecycle outbox
delivery persistence/control.
`business/market_data_ports.py` owns public WebSocket construction,
market-strategy/ticker/spread projection, and tick-persistence contracts.
`OrderEngine` and
`StealthOrderManager` default to explicit stateless no-ops only for projection
and hook capabilities when constructed outside the canonical runtime.
Persistence capabilities are required explicitly. `main.py` supplies one
production database adapter for every implemented execution persistence port
plus the dashboard and retained registry adapters. The
default fill logger is registered before the event-stream subscriber, retaining
the established callback order. Hook exception semantics remain owned by the
WebSocket, fill, and placement registries. Stealth lifecycle producers instead
commit canonical state and version-3 event-time evidence through operation-
specific database transactions. `StealthLifecycleDispatcher` is the composed
durable projection, retry, quarantine, and exact-requeue owner for those rows.

## Runtime Layers

1. **Ingress Layer**
- Public Coinbase ticker/heartbeat envelopes flow through
  `PublicMarketDataComponent.on_message`; authenticated
  user/futures-balance/heartbeat envelopes enter through
  `OrderEngine.on_user_message` on a separate `WSUserClient` connection and are
  owned by its `UserFeedProcessor`.
- Operator JSON-RPC requests flow through `operator_api.protocol` validation
  into the explicit `OperatorWebSocketTransport.handle_client_message`
  dispatcher.
- A newly registered operator socket is excluded from notification fanout until
  its validated bootstrap response is sent. It then receives fresh targeted
  runtime and stealth catch-up projections; direct correlated reads, including
  deployment health, do not require notification eligibility.
- After dispatch, handler success payloads flow back through the originating
  method's closed result schema before serialization. A producer-contract
  mismatch fails closed as one correlated indeterminate internal error; it is
  never treated as retry permission for a possibly completed mutation. After
  that error is sent, each projection requested by the completed handler is
  attempted independently so authoritative state can still reveal the outcome;
  projection failures are logged and cannot rewrite the terminal response.
2. **Domain Layer**
- `OrderEngine` handles flat parent/child cache hydration, placement-to-execution
  status projection, authoritative execution effects, terminal follow-up
  creation, and ownership classification. Runtime/operator publication goes
  through its injected projection sink rather than a reverse import of
  `dashboard_server.py`.
- `StealthOrderManager` handles stealth creation, condition checks, reveal, repricing/rearm, manual Rehide, intentional cancellation, and move-revealed execution.

3. **Persistence Layer**
- `database/order.py` owns canonical table definitions, forward migrations,
  and the trading write/read API.
- `database/execution_persistence.py` is the concrete execution adapter. The
  manager and engine consume typed stealth, parent, exact-execution, ledger,
  and audit capabilities and never import database helpers or store a raw
  database client.
- `database/market_data_persistence.py` owns lazy `market_tick` DDL, conditional
  removal of legacy numeric typmods, additive execution-identity migration,
  inserts, retention, and history reads behind the market-data-owned
  persistence contract. Inserts, retention, and history reads all enter one
  locked lazy-storage preparation path, so a fresh-database warm read cannot
  outrun table creation. Storage preparation and history reads use separate
  short-lived connections; row writes and retention retain the shared runtime
  client. Metrics and recorder modules contain no SQL or database import.
- Database-backed order records are the durable authority. `OrderEngine` and
  `StealthOrderManager` hold working execution state; dashboard payloads,
  event-stream rows, and lifecycle audit markers are projections and must not
  be used as competing sources of order truth.
- `database/schema.py` is the single ordered additive bootstrap plus shared
  schema-ownership, fresh/existing-state, and required-table verification,
  used by deployment, test provisioning, and destructive reset recreation.
- `scripts/bootstrap_runtime_database.sh` is the database-only deployment
  boundary: mandatory explicit variables, read-only database/user and selected
  state validation, bootstrap, required-table verification, and existing-mode
  row-count preservation proof.
- `scripts/deploy_runtime.sh` composes the clean release gate, exact
  reference-host performance gate, database bootstrap, canonical paused
  runtime, operator WebSocket health proof, and built-console health proof
  while remaining foreground-owned for an external supervisor. The
  performance step runs the two existing exchange-free baselines once against
  fixed versioned budgets and isolated port-9876 state before the runtime
  database is touched.
- `scripts/operator_console.sh` is the one pinned frontend bootstrap,
  validation/build, and production-asset verification path reused by setup,
  release validation, and deployment.
- `database/database.py::PostgresDB` serializes cursor/transaction access with an RLock.

4. **Audit/Reconciliation Layer**
- Startup and periodic diff against exchange open orders.
- Historical fills audit against `fill_ledger` and `order_event_stream` ownership evidence.
- Stealth lifecycle producers commit canonical state and immutable outbox rows
  atomically. The owned dispatcher projects event, history, eligible snapshot,
  and latest-marker rows with the delivery acknowledgement in one idempotent
  transaction; retry or quarantine is isolated per logical order lane.
  `main.py` composes one coalescing signal into the canonical persistence
  adapter and that dispatcher. An outbox-producing adapter operation signals
  only after its database helper returns from commit; signaling is best-effort
  and cannot change the committed producer result. The signal is only a local
  latency hint: the unchanged one-second durable poll remains authoritative
  when a hint is absent or lost.
  Lifecycle history and eligible snapshots are non-cascading retained audit
  projections. Guarded cleanup removes terminal canonical stealth state only
  after delivery, while read-only audit derives archived logical ownership
  from retained flat-lineage execution-owner identity and terminal history.

5. **Presentation Layer**
- Named runtime, stealth-order, ticker, and spread JSON-RPC notifications for
  the unified console.
- A verified TypeScript/Vite console served from the operator listener as the
  sole supported browser operator client.
  One same-origin session projects runtime, lifecycle-delivery, market,
  strategy-family, conservative exchange exposure, repricing, fee-regime, and
  execution evidence into bounded client state. It owns review-bound creation,
  interventions, root maintenance, backup/import, recovery, and guarded cleanup
  without a parallel command path. Stage 6B retired the standalone HTML
  prototypes, their browser-local histories, and speculative calculators.

## Enforced In-Process Boundaries

The directory names above are navigation aids, not enforceable layers:
`core/`, in particular, contains both shared domain vocabulary and high-level
runtime orchestration. `module_boundaries.toml` therefore assigns each
supported runtime module to an explicit composition, operator, execution,
reconciliation, market-data, persistence, exchange, integration, domain, or
logging zone. `tests/regression/test_module_boundaries.py` rejects undeclared
modules, new reverse-zone imports, new import cycles, new broad/untyped
constructor capability surfaces, and new reflection mechanisms that can hide
those surfaces.

The contract records three reverse-zone import edges, no strongly connected
runtime import component, 19 broad constructor capability surfaces, and five
reflection/namespace escape signatures. Item 4 retired the configuration edges
and former import cycle; the supported operator-surface cleanup retired six
more import-debt edges and one reflection signature. Execution Core stage 5.3
then retired seven execution-to-dashboard/integration imports and one broad
manager hook capability by introducing narrow injected ports. Stage 5.4A
retired the unused parallel conditional lifecycle, its database reverse import,
and its broad database-client capability. Stage 5.4B.1 restores the active
fill-ledger query contract and moves its SQL access behind a narrow structural
port and canonical database adapter. Stage 5.4B.2 moved event-stream and the
then-best-effort lifecycle-audit writes behind a second narrow protocol
implemented by that same adapter, without combining their transactions or
failure paths. Stage 9.2C later retired those independent lifecycle writers
and the synchronous registry; lifecycle history, eligible snapshots, and
lifecycle event-stream rows are now idempotent durable outbox projections.
Stage 9.3A removes the two remaining canonical cascade links from lifecycle
history and snapshots, preserving delivered evidence through ordinary cleanup
without changing producer or dispatcher ownership.
Stage 5.4B.3 moves the bridge's deterministic span parent-row lookup behind
`SpanParentOrderReader`, also implemented by the same adapter. The read remains
inside the existing all-rung action-lock scope and retains fail-closed preflight
behavior without moving SQL or transaction ownership. Stage 5.4B.4 moves the
cancelled-parent workflow behind `CancelledOrderMovePersistence`; `MoveManager`
contains no database import, `OrderEngine` uses one construction path, and the
same adapter delegates to canonical helpers without combining their existing
transactions or changing their failure policy.
Stage 5.4C.2 moves manager-owned stealth-state, reveal/move audit, and parent-row
operations behind required `StealthOrderPersistence` and
`StealthParentPersistence` capabilities. The bridge discovers persisted active
IDs through a manager-owned query rather than raw-client reach-through, and its
dead duplicate reveal-history path is removed. Canonical helpers retain the
existing per-call transaction and failure behavior.
Stage 5.4C.3 moves the engine's five parent/flat-lineage operations behind
required `EngineParentPersistence`, implemented by the same explicit-client
adapter. The engine no longer accepts or stores `database.order` as a module-
shaped capability. SQL, locks, transaction scopes, call ordering, memory-
publication ordering, and failure policies stay with their existing owners.
The removed adoption paths were incompatible with the flat no-reparenting
contract, and the removed duplicate probe had no surviving `order_child`
implementation. The retired partial-fill strategy is no longer a future
persistence boundary; factual execution-progress durability must be redesigned
before that boundary moves. At that checkpoint, Hotpoint persistence remained
separate. Stage 5.4C.5 adds required `HotpointPersistence`; the same explicit-
client adapter supplies typed restart history, typed decay candidates, and one
atomic accepted-root-plus-execution-identity commit. `OrderEngine` no longer
imports database helpers for Hotpoint. Unsafe hydration disables that optional
feature without blocking ordinary startup, and decay cancellation sends only
the accepted exchange ID through its narrow cancellation client.
Stage 5.5 adds required consumer-owned WebSocket client/factory ports.
`main.py` owns credential configuration and constructs one shared concrete
factory; each factory call creates a fresh public or private SDK client and
wrapper. `OrderEngine` retains role-channel selection, connection lifecycle,
private generation/reconnect/backoff, and cleanup, but no longer imports the
Coinbase transport or stores credentials. The adapter translates SDK
closed-connection exceptions into the project connection exception.
Stage 5.6 moves the retained `order.py` compatibility functions behind the
same composed `ExecutionCore` as the dashboard. `main.py` also supplies a
narrow detached product-metadata reader for optional legacy price camouflage;
the adapter retains no bridge or manager capability. Direct span requests now
cross the shared atomic application-command admission boundary, while legacy
request translation and response shaping remain in the operator adapter.
Public market-data Stage 6.1 constructs one metrics tracker and one bounded
tick recorder in `main.py`. `OrderEngine` temporarily remains the public-feed
and ticker-worker owner, but consumes those explicit instances rather than
process singletons. Recorder submission under `ticker_lock` is bounded and
non-blocking; DDL and INSERT work runs on the recorder worker through
`DatabaseMarketDataPersistenceAdapter`. The dashboard receives only a metrics
snapshot callable, and asynchronous history replay cannot replace a newer live
latest-price marker. At that checkpoint, actual public-feed ownership
extraction remained separately gated as Stage 6.2.
Stage 6.2 adds one instance-owned `PublicMarketDataComponent` and moves public
connection fan-out, parsing, cross-replica deduplication, bounded ingress and
recovery, latest-ticker state, ordered ticker effects, telemetry, metrics, and
health out of `OrderEngine`. The engine now owns only the authenticated private
feed and execution lifecycle. Both owners call one external mechanical
connect/subscribe/poll/disconnect runner, while public SDK retry and private
engine generation/reconnect/backoff retain their prior owners. Item 6 has no
remaining reverse imports. The ownership extraction reduces the boundary to
3/0/19/5 without changing public continuity semantics; that behavioral review
remains separately gated as Stage 6.3. Observation-only Stage 6.3A assigns a
stable ID to each public worker, advances its generation on every SDK open, and
records bounded sequence/heartbeat evidence before the established filters and
admission path. Those observations have no ticker, reconnect, reset, or strategy
authority. Connection-aware short-window deduplication and aggregate blind-
interval policy were separately gated as Stages 6.3B and 6.3C. Approved Stage
6.3B replaces the payload-only 120-180 second buckets with a bounded 250 ms
occurrence correlator. Channel plus event payload remains the normalized hash;
replica/generation identifies a source inside one cohort, so another replica's
near-simultaneous copy is suppressed while a same-source repeat opens a new
admitted occurrence.
Stage 6.3C is now implemented as a separate authority from passive replica
health. One aggregate union-liveness tracker arms after initial usable public
evidence and, after more than three seconds without any configured heartbeat
or ticker envelope, orders one unknown-count all-product continuity boundary
before the first admitted recovery ticker. Exact counts remain limited to
locally discarded queue events. This resets only in-progress continuous
price/spread holds; it does not change reconnect, readiness, deduplication,
strategy definitions, or already-triggered state.
The separately approved terminal-origination checkpoint adds required
`TerminalFollowUpPersistence` without authorizing factual-progress or hotpoint
work. Ordinary terminal events use `(source placement client_order_id,
FollowUpKind)` as a durable identity, and the concrete adapter delegates one
atomic child/lineage/cancellation-count/decision transaction to the canonical
database owner. Process-local claims remain a latency guard only.
Later approved repairs replace both move-creation transaction gaps. Automatic
move-on-cancel finalization and manual creation now serialize through a row lock
on the original parent. Automatic finalization then claims one exact pending
row and inserts its replacement root while completing that row in the same CTE
statement. Manual creation durably records a caller UUID plus normalized
request fingerprint, replays exact retries, rejects changed reuse, and inserts
its new root and completed audit together. A partial unique index permits one
unfinished pending row per original root, and a separate partial unique index
permits one row per non-null manual command ID, while completed audit rows
remain one-to-many per original root. Neither path places the replacement on
Coinbase.
Remaining exact debt is assigned to
modular-monolith checklist items 5-8 and is not a package-wide permission for
additional coupling.

Static inspection cannot prove arbitrary Python aliasing, monkeypatching,
returned objects, or runtime dispatch. Full component isolation requires the
narrow protocols/facades and explicit composition planned by later checklist
items. See `MODULE_DEPENDENCIES.md` for the dependency matrix, debt policy, and
maintenance procedure.

Operator projection dispatch remains synchronous. Order, position, and engine-status
publication can occur inside existing engine critical sections, and ticker and
spread publication occurs under the public component's `ticker_lock`. The
dashboard sink therefore
delegates only to bounded in-memory mutation or event-loop scheduling; future
adapters must not add blocking network or database work at these call sites.

## Threading Model

`OrderEngine.start_background_threads()` starts:
- exactly one private connection when private channels are configured; every
  reconnect receives a fresh adapter-created SDK client, with SDK retry disabled
  for the engine-owned private generation/reconnect loop. Consecutive
  pre-LIVE/desynchronized failures use bounded exponential backoff; the circuit
  requests a runtime pause at its threshold and continues only capped half-open
  attempts until shutdown or a healthy LIVE generation resets it
- one worker for the single private ordered reducer queue
- periodic parent/child reconciliation loop
- dashboard status monitor loop
- fee manager refresh loop (hourly)

`PublicMarketDataComponent.start()` then starts, before readiness:

- `websocket_thread_maximum` redundant public connections for configured public
  channels, each with a stable replica ID, a fresh adapter-created client, and
  public SDK retry; every initial or retry-owned open advances that replica's
  observation generation
- one worker per public channel (ticker and heartbeat in the canonical runtime)
- bounded market tick persistence worker and retention sweeper (when the
  explicit recorder is configured)
- asynchronous market-metrics history replay (when its reader is configured)

Product topology is resolved once from the immutable startup configuration.
`spot` and `derivatives` name exact execution instruments used by the private
feed and order placement. Each execution product has one public source: itself
unless `ticker_to_trading` supplies a direct exceptional source. The public
component subscribes only to those sources; startup fetches and validates the
union. A missing/disabled required product aborts startup. Incoming evidence is
resolved once to its execution target for strategy, metrics, fee signals, and
operator product identity while retaining the Coinbase source as provenance.
CDE funding/collateral is outside this symbol-routing contract.

Parent/child reconciliation reads the flat `order_parent` table once per cycle.
It builds roots and linked rows in two passes, validates that every link points
directly to a retained root, and atomically replaces both disjoint maps only
after the complete snapshot succeeds. Lazy hydration uses the same row
classifier and root-entry shape. Neither path queries `stealth_orders` per root
or recalculates persisted replacement counters from lineage size.

`RuntimeController` is constructed in non-admitting `STARTING`. Stop hooks and
the default-on `ENGINE_START_PAUSED` latch are installed before any operator
surface is exposed; an explicit false value opts into automatic readiness as
`RUNNING`. `StealthOrderBridge.start()` then performs strict database
hydration and starts only the stealth DB reconciliation loop (`30s` cadence);
this passive hydration now precedes dashboard startup and does not enable
reveal decisions. The dashboard may answer queries/admin commands while
startup continues, but every configured originating message is rejected as
`STARTING`.

After startup exchange/local and exact-execution reconciliation succeeds,
`activate_decisions()` builds every active order's derived schedule and starts
one event/deadline worker. An incomplete hydration, unresolved exact execution,
quarantine, pending terminal/rearm effect, or failed schedule build blocks
engine startup. Reconciliation has no environment bypass. Periodic drift and
durable exact-work recovery start next, followed by
`OrderEngine.start_background_threads()`. Its readiness callback starts
`PublicMarketDataComponent`; only after required public worker activation
returns does the callback call `RuntimeController.complete_startup()`
and publish `PAUSED` by default, or `RUNNING` when startup pause was explicitly
disabled. This boundary proves that every required, non-fail-soft
`Thread.start()` call and
the synchronous initial fee-refresh attempt returned. It does not prove that
the fail-soft market-tick/hotpoint workers started, that parent/child hydration
completed without a swallowed error, that either
filtered fee request succeeded, that websocket connection/subscription
completed, that a first Coinbase snapshot arrived, or that metrics warm-load
finished.

Periodic reconciler hook registration plus thread start is one bounded atomic
startup action. Bridge hydration and schedule construction, plus OrderEngine
DB/REST preparation, run outside component lifecycle locks. Sticky stop
checkpoints surround those potentially blocking stages; only bounded
callback/thread/scheduler publication is serialized with `stop()`. A stopped
component therefore cannot publish or revive a worker, and a partial
worker-start exception forces cooperative cleanup before readiness.

An already-started Coinbase REST call is not force-cancelled and has no
project-configured request timeout. Stop can return while that call is still
blocked, but its post-call checkpoint prevents subsequent websocket launch or
runtime readiness. Each websocket worker owns and closes its wrapper in a
`finally` block once connection was attempted; a connection call that never
returns cannot reach that cleanup until the SDK call unwinds.

Runtime drain has one owner; concurrent callers receive the same terminal
result, and a hook registered while the effective state is `DRAINING` is
invoked immediately and counted until it returns, instead of being stranded
behind an earlier hook snapshot. A hook registered after `STOPPED` is also
invoked immediately, but necessarily runs outside the already-published
terminal result. `STOPPED` is the logical admission/accounting terminal state.
Bounded component joins or a drain timeout may still leave cooperative daemon
work exiting; the guarantee is no new component activation or readiness
revival, not that every OS thread has already terminated.

Fill handling remains allowed during `STARTING`, including persistence of
local hidden follow-up plans for existing exposure. Their exchange reveal is
still admission-gated. Worker-originated hotpoint placement is separately
wrapped in atomic admission/inflight registration, so it can retain detector
history but cannot submit while `STARTING`. A trigger emitted during startup is
skipped, not queued for readiness replay; a later qualifying fill is required
to produce another placement attempt.

The decision scheduler owns one `Condition`, an ordered bounded market-event
FIFO, and one monotonic generational deadline heap. It has no DB, REST, or
lifecycle authority. Market-event overflow is explicit and fail-closed:
one bounded aggregate boundary carries exact loss counts for every discarded
product while preserving any unknown-count aggregate feed boundary and, when
applicable, the single retained newest snapshot. The typed boundary retains its
cause/evidence distinction through repeated recovery. An intrinsic event field
distinguishes snapshots from control-only boundaries; payload shape is not
semantic. If the worker stops unexpectedly or an authoritative
runtime schedule cannot be rebuilt, the bridge clears readiness, terminally
stops the scheduler, emits one diagnostic, and pauses originating work. A
later operator resume is paused again on the next rejected publication;
restart plus hydration/reconciliation is required. Due
deadlines are dispatched before queued market events, and the worker handles
at most one market event before checking the heap again, so a hot ticker
backlog cannot starve time/admission/anchor wakes.

`PublicMarketDataComponent` treats its bounded ticker queue as an explicit
continuity boundary. On overflow it serializes producers, retains the newest
envelope, carries forward any earlier typed boundary, and records exact loss
counts per product. Its ticker worker publishes one merged boundary before the
retained snapshot reaches the stealth scheduler. Coinbase's top-level message
timestamp travels with that envelope; it is not expected on each ticker row.
The local monotonic receipt time is sampled at public `on_message` entry,
used by the short-window correlator, attached only after correlation, and
retained with the selected overflow
envelope.

Before the bounded ticker queue, the component structurally admits each raw
correlated occurrence. A ticker event must be a dictionary, `tickers` must be
a list, and every admitted row must be a dictionary with an exact configured
public-source product ID. Valid siblings retain wire order. A malformed event,
container, row, missing/invalid identity, or unconfigured identity is removed
before the sole worker and creates one unknown-count, all-configured-product
`PUBLIC_TICKER_STRUCTURE_INVALID` boundary. When no row survives, an empty
control-only event carries the boundary without becoming a market snapshot.
The existing ingress lock and queue-recovery path merge and preserve it before
any surviving row reaches the stealth scheduler. Structurally unusable ticker
envelopes do not advance aggregate liveness; structurally valid empty lists
retain their established no-op semantics. Unexpected downstream strategy,
projection, telemetry, persistence, or anchor failures remain loud rather than
being swallowed by a worker-wide exception loop.

After dequeue and before the first per-ticker side effect, the component
parses the four consumed numeric fields once. Present Boolean, malformed,
overflowing, non-finite, or negative values become the established `0.0`
unavailable sentinel; missing fields retain unavailable semantics. Strategy,
cache, presentation, telemetry, metrics, adaptive volume, and anchor consumers
therefore cannot observe `NaN` or infinity. This is field-level evidence rather
than a whole-product continuity boundary: the ordered sanitized row resets only
the continuous condition whose required field is unavailable and preserves
valid sibling evidence. Correlation and queue selection still use the raw
event.

That same admission step treats a positive finite `best_bid > best_ask` as one
unusable quote pair. Both sides become the `0.0` sentinel because the system
cannot prove which side is wrong; equality remains a valid locked quote with a
zero spread. Price, volume, ordering, and aggregate liveness continue, while
spread truth resets and quote-dependent reveal/anchor pricing uses its existing
configured-limit or last-trade fallback. A shared domain helper protects direct
bridge, evaluator, projection, telemetry, and audit-derivation compatibility
paths. Fixed quote-fault diagnostics count the condition without creating a
continuity boundary, reconnect, or retry.

`CrossReplicaEventCorrelator` retains at most 10,000 non-refreshing occurrence
cohorts for raw JSON event values, including non-mapping structural faults.
The first source wins; a different `(replica_id, generation)` joins
and is suppressed once; and a repeat from a source already represented in all
live cohorts opens a new occurrence. Claim-time monotonic expiry removes the
former rotation worker. Missing identity, invalid time, serialization failure,
or capacity pressure prefers possible duplicate delivery over uncertain market
evidence loss. The component health snapshot exposes only bounded process-local
correlation counters; it provides no strategy or continuity authority.

Before those established filters and queue decisions, the component passively
observes the top-level envelope for the callback's stable replica and current
generation. One fixed replica record retains message/channel counts, sequence
and heartbeat counter baselines, anomaly totals, and monotonic age/staleness.
Reconnect opens reset only per-generation baselines. The published Coinbase
material does not give a sufficiently consistent sequence-scope contract, so
gaps, duplicates, regressions, and stale heartbeats are diagnostics only. They
cannot reject an event, request reconnect, or directly publish a strategy
continuity boundary.

Separately, `AggregatePublicFeedContinuityTracker` retains only the latest
usable union evidence across configured heartbeat and ticker channels. It uses
the same three-second monotonic threshold as the health projection, arms
without a startup reset, and emits only when a later envelope proves a
recovered blind interval. That evidence carries an interval count and maximum
duration but no fabricated missing-event count. The component atomically
attaches the pending all-product boundary to the next admitted recovery ticker
and preserves it through both bounded queues. An observer defect produces the
same unknown-count fail-closed ordering. Shorter gaps, unrecovered silence, and
ticker omissions while heartbeats continue remain outside what this mechanism
can observe.

`PeriodicReconciler.start()` starts:
- deep exchange-vs-local audit loop (`15m` default)

### Locking and Concurrency

Primary lock boundaries:
- `OrderEngine.orderbook_lock`: guards in-memory order/parent/child mutations.
- `OrderEngine._coid_handler_locks[client_order_id]`: serializes ensure-parent-row,
  guarded status projection, and delta processing per COID.
- `PostgresDB._cursor_lock`: serializes cursor/commit/rollback on shared connection.
- `RuntimeController` state lock + inflight lock: lifecycle state and drain accounting.
- `PublicMarketDataComponent._ticker_ingress_lock`: serialized ticker enqueue and explicit
  full-queue recovery across concurrent websocket producers.
- `PublicFeedHealthTracker._lock`: protects the fixed configured-replica map,
  generations, counter baselines, and anomaly totals. Per-connection callback
  locks bind a message to one generation; health snapshots are detached.
- `CrossReplicaEventCorrelator._lock`: atomically matches connection
  generations to bounded channel/payload occurrence cohorts and protects its
  detached counters; it performs no queue, strategy, or reconnect action.
- `MarketTickRecorder` throttle, health, and lifecycle locks plus its bounded
  queue: at most one submitted sample per product/interval, explicit
  telemetry-only loss on saturation, and sticky start/stop ownership. Its
  worker performs database operations outside `ticker_lock`. Lazy storage
  preparation is serialized per adapter and uses an independent connection, so
  a legacy-schema lock wait cannot occupy the shared order cursor.
- `UserFeedProcessor._user_reducer_lock`: serializes private-envelope reduction
  against connection-generation changes; `_user_feed_lock` protects only the
  authenticated stream phase, generation, connection sequence, and bootstrap
  accumulator state plus the bounded current-process desynchronization
  diagnostic. The diagnostic count and last allowlisted incident are recorded
  before optional log emission and remain visible across successful connection
  generations; they reset on process restart and are not durable audit
  evidence. A per-generation in-flight condition prevents a new generation
  from hydrating while an admitted old-generation lifecycle is still executing.
- `UserFeedProcessor`'s keyed dispatcher: FIFO completion for the full
  live lifecycle of one `client_order_id`, while unrelated COIDs may execute
  concurrently. All live rows in one Coinbase envelope are admitted atomically;
  pending work is bounded by `queue_maxsize`, and admission failure
  desynchronizes the private generation instead of partially accepting it.
  The narrower `_coid_handler_locks` remain limited to parent assurance plus
  delta ingestion and are not the lifecycle ordering boundary.

`OrderEngine` retains thin private-name delegates for existing integrations,
but the processor is the only implementation and state owner. Its
`snapshot_metrics()` result is exposed through `OrderEngine.get_user_feed_metrics()`
and included under dashboard `engine_status.user_feed`. The snapshot includes
the current-process desynchronization count and the last incident's UTC time,
generation, reason, and bounded allowlisted details; it never retains an
authenticated raw payload.
- `StealthOrderManager._orders_cache_lock`: short structural snapshots and
  insert/clear operations for the local stealth cache; it is separate from the
  database creation lock.
- `StealthOrderManager._market_cache_lock`: atomic ticker snapshot replacement.
- `StealthEventDeadlineScheduler` condition: market FIFO, deadline heap, and
  per-`stealth_order_id`/purpose generations, including transient
  worker-captured deadline ownership.
- `StealthOrderBridge` per-order action locks: serialize schedule publication,
  complete root/follow-up creation, reveal/reprice/cancel, continuity reset,
  price-condition edits, websocket exchange-ID enrichment, and terminal
  execution updates for one logical stealth order.

Concurrency safety mechanisms:
- Public short-window occurrence cohorts via the component-owned
  `CrossReplicaEventCorrelator`; `EventProcessor` and `EventBridge` remain only
  as compatibility utilities outside canonical public ingestion.
- Follow-up claim ledgers (filled/cancelled namespaces) to prevent duplicate child creation.
- Replacement-slot claim accounting to enforce `max_order_replacement` under race.
- Stealth mutation claims (`move`, `reprice`, `rehide`) prevent conflicting concurrent mutation.

## Lifecycle State Machine

`RuntimeController` states:
- `STARTING`: initial fail-closed state; originating work is rejected while
  hydration/reconciliation/scheduler/worker startup completes.
- `RUNNING`: full admission.
- `PAUSING` -> `PAUSED`: no new originating work; cancels/fill handling continue.
- `DRAINING`: shutdown requested; no new originating work.
- `STOPPED`: terminal state.

`request_pause()` during `STARTING` latches a pause without changing state, so
`resume()` cannot open admission early. `complete_startup()` consumes that
latch and publishes `PAUSED`; otherwise it publishes `RUNNING`. A shutdown
that reaches `DRAINING` or `STOPPED` cannot be resurrected by late readiness.
Dashboard shutdown changes state to `DRAINING` and starts its non-daemon drain
worker before awaiting the acknowledgment, so a disconnected UI cannot orphan
cleanup. Python signal handlers first publish a lock-free sticky shutdown
intent, then delegate lock-taking drain work to the sole drain worker to avoid
re-entering a lifecycle transition on the interrupted main thread.

Dashboard `engine_status.engine_state` samples RuntimeController at each engine
status publication. Its `running` field is true only after OrderEngine worker
launch, public-component worker launch, and readiness publication have
completed and the controller is admitting; STARTING, PAUSED,
DRAINING, and STOPPED would each have `running=false` when sampled. Monitor and
stop publications share the engine's short lifecycle commit boundary, so a
status snapshot prepared before stop cannot overwrite the stop hook's false
value. That hook normally publishes DRAINING; the later logical STOPPED
transition is immediately visible through `v1.runtime.status` but is not
republished by OrderEngine. The stealth-manager UI additionally uses the
bootstrap/runtime-status result to render the exact
authoritative state and enables its confirmed Resume control only in PAUSED.
Other consumers may still collapse `running=false` into a stopped label.

`engine_status.threads_active` counts only engine-private connections and
workers; public component threads are not folded into that existing operator
field.

Admission is enforced at dashboard and engine-originated entry points. The
main-owned shutdown order first runs OrderEngine's startup-quiesce/status hook.
That hook sets the local stop event only while background startup is incomplete;
for a fully started engine it publishes `DRAINING/running=false` while preserving
fill/event workers. Public market production stops next, then the stealth bridge
drains, and only then does full OrderEngine cleanup stop the authenticated feed
and remaining workers. The periodic reconciler hook is registered later during
startup. Inflight critical sections (`track_inflight`) are allowed to finish
within the drain timeout.
Scheduler-owned reveal and anchor actions use `track_admitted_inflight` so the
admission decision and inflight registration share one state-lock boundary:
pause either wins first or the already-admitted action drains as existing work.
Operator strategy maintenance uses the parallel atomic
`track_maintenance_inflight` boundary: only `RUNNING` and `PAUSED` may register,
and a concurrent shutdown either observes the registered operation and drains
it or wins first and rejects it. Operator cancel and guarded cleanup are
wind-down work tracked through `track_inflight`, so they remain available in
`DRAINING` but cannot begin after `STOPPED`. Runtime status, pause, resume, and
shutdown are exposed by `ExecutionCore`; `RuntimeController` owns construction
and fallback execution of the non-daemon drain worker.

## Core Data Flows

### 1. User Order Event Flow

1. The sole private `WSUserClient` receives a complete authenticated envelope.
   Generation, connection-global sequence number, timestamp, channel, and
   events remain attached through one bounded ordered reducer queue. Subscription
   acknowledgements, heartbeats, user orders, and futures-balance messages all
   advance the one sequence watermark for that connection generation.
2. The user reducer moves through `AWAITING_SNAPSHOT -> BOOTSTRAPPING -> LIVE`.
   Initial order pages (`snapshot` plus compatibility `patch`/`update` pages)
   accumulate by `client_order_id`; the first page below 50 completes the
   venue set. Ten seconds without the initial order snapshot or without a short
   terminating page, a sequence discontinuity, channel or dispatcher queue
   overflow, conflicting duplicate, or malformed known payload moves the
   generation to `DESYNCHRONIZED` and requests reconnect.
3. A completed bootstrap performs one drift comparison and in-memory
   hydration. Snapshot order rows are also persisted as provisional execution
   observations; they never become fills or directly originate follow-ups.
   Positions are reduced independently and cannot change the order bootstrap
   phase when no `orders` member is present.
4. Post-bootstrap `update` and `patch` rows are validated as complete canonical
   lifecycle snapshots, then all rows from the complete envelope are admitted
   atomically, keyed by `client_order_id`, and routed exactly once through
   `process_user_order`. The cumulative `total_fees` field may be finite and
   signed; every other numeric field retains its existing nonnegative or
   positive admission rule.
5. `process_user_order` normalizes payload, resolves ownership, ensures the
   parent row, and atomically appends the raw observation while advancing only
   monotonic provisional high-watermarks in `order_execution_state`. The
   accepted total is leaves plus cumulative filled quantity; a changed size or
   limit price requests verification without mutating stored venue terms.
   Immutable audit retains a signed provisional fee, while the conservative
   fee high-watermark remains nonnegative.
6. A cumulative advance, terminal observation, or venue-term disagreement
   durably requests exact work.
   The keyed WebSocket FIFO does not block on REST; `ExecutionReconciler`
   coalesces work by `client_order_id`.
7. Nonterminal WebSocket status may update the working projection. Terminal
   status is logged and retained as evidence only; no terminal persistence,
   eviction, rearm, fill hook, or follow-up runs from that row.
8. After authoritative REST convergence, the engine projects exact status,
   size, price, fees, cancellation/rearm, and terminal effects through the
   single canonical handlers.

User-channel rows are eventually consistent cumulative order projections;
terminal status is not an end-of-stream barrier, and snapshots cannot
reconstruct individual executions. REST Get Order plus fully paginated List
Fills are authoritative for exact execution identity, size, price, fees, and
time.

### 2. Stealth Lifecycle Flow

1. Declarative spans are planned server-side before any write. The planner
   validates and product-normalizes every rung, apportions the effective total
   size in base increments, derives deterministic `client_order_id` values from
   `span_id`, and materializes flat Parent+Children linkage or independent
   roots. The bridge acquires every new-SID action lock in deterministic order
   and then delegates each rung to the existing single-order creation path.
   Span persistence is resumable, not atomic: validation failure writes
   nothing; a runtime failure stops later rungs and returns an explicit partial
   result; retry verifies matching durable rows and creates only missing rungs.
2. The bridge reserves the new `stealth_order_id` and owns its per-order lock
   across the manager's complete creation transaction. `create_stealth_order`
   persists root order and in-memory state, emits `CREATED`, and publishes the
   schedule before a ticker can evaluate that SID. The same ownership covers
   follow-up post-create metadata persistence.
3. The public component's ticker worker publishes a defensive normalized
   snapshot to the bridge before dashboard/metrics work. The scheduler preserves websocket arrival
   order and evaluates only active orders for that product. Coinbase's ticker
   event time is preserved (UTC-normalized; host UTC is only the fallback), so
   an engine queue delay does not silently lengthen a configured hold. A
   detected upstream queue loss or out-of-order timestamp breaks continuous
   evidence before a retained/newer ticker can start a new hold.
4. Fixed time conditions use stable wall-clock deadlines. Price and spread
   conditions use continuous-hold deadlines: a true event starts `PENDING`, any
   later false, unusable, or failed-to-evaluate ordered event emits
   `CONDITION_RESET` and returns to `HIDDEN`, and elapsed time alone cannot
   trigger. If that reset cannot be persisted, decision readiness is
   terminally latched off until restart. A true ordered event at or after the
   deadline commits `TRIGGERED`. Zero hold commits on the first true event.
   Every condition type uses the same fail-closed persistence boundary for
   `PENDING` and `TRIGGERED`: a failed write restores the prior in-memory
   state, requests a runtime pause, and raises before logging success,
   lifecycle publication, schedule invalidation, or reveal.
   Jitter, volume, ratio, and composite conditions retain the compatibility
   recheck path; they were not redefined by this scheduler change. Activation
   rejects malformed configurations that would fail on every recheck while
   retaining their existing fallback semantics.
5. `TRIGGERED` is a committed snapshot. Runtime pause can defer placement, but
   later market events do not roll it back; reveal admission and inflight
   registration are atomic. Closed admission leaves no recurring trigger retry;
   the admission-open hook schedules one immediate retry per eligible order.
   Running retries use the existing 100 ms cadence with one successor owner.
6. Anchor deadlines only mark a logical order due. The next live ticker for its
   product claims that deadline generation and invokes the existing manager
   repricing path; stale generations are no-ops and anchor repricing REST/DB work
   does not run on the decision worker. The ticker may atomically claim either
   an active heap deadline or a wake already captured by the worker, so the
   first eligible post-deadline ticker cannot miss the handoff window. Anchor
   eligibility uses that ticker's ingress monotonic time, not the later time at
   which dashboard/metrics work finishes. Batch processing rechecks admission
   per SID, atomically registers admitted anchor work with `RuntimeController`,
   and retains or rebuilds unstarted due work if pause/drain or decision
   readiness loss begins.
7. Reveal plan resolves submitted price (`configured_limit`, `top_of_book`, or `midpoint`) and post-only policy.
8. Placement happens via REST. For placement client order IDs that differ from
   the owning logical `stealth_order_id`, `StealthOrderManager.reveal_order_slice`
   pre-inserts an `order_parent` row linked to the original strategy root before
   the REST attempt and records that SID in
   `execution_owner_client_order_id`, so a racing WS user-channel event has
   durable ownership before the accepted-placement index exists. If REST raises
   or Coinbase returns a
   rejected placement, the reveal path records a failed reveal event but
   leaves revealed size, remaining size, and active placement pointers
   unchanged.
9. Reveal events and lifecycle transitions persist to audit/history tables.
   The manager serializes those records and invokes its required typed
   persistence capability; the bridge does not duplicate reveal-history
   recording. Canonical `stealth_orders.revealed_orders` remains a JSON array
   of objects when immutable state snapshots pass through later lifecycle
   commits. Startup and lazy hydration reject non-object entries, so malformed
   accepted-placement history makes hydration incomplete instead of being
   skipped while the placement-ownership index is rebuilt.
10. Anchor repricing of a revealed order uses the accepted reveal event as live-placement truth, persists a `pending_rearm` cancel intent, and requests cancellation without placing a replacement. The default `return_to_hidden=true` mode keeps the order `REVEALED` until the matching authenticated `CANCELLED` event returns that placement's size to hidden inventory. The same intent may be superseded with `return_to_hidden=false` when terminal local state must win (for example, an operator cancel during an in-flight rearm); this reuses the acknowledgement path rather than adding another cancel protocol. A fill aborts the rearm, and every non-terminal/ambiguous cancel outcome leaves the intent pending. The existing condition evaluator and reveal path own all later re-entry. Repricing fails closed when one tracked cancellation cannot account for all revealed exposure; multi-live sizing layouts are intentionally unsupported by this minimal path.
11. The operator Move-revealed flow remains a distinct direct cancel-and-replace action with audit row insertion; it is not the automatic cancel-to-hidden rearm path.
12. Manual Rehide enters the same persisted rearm/confirmation path without requiring anchor repricing or a price change. It preserves the configured price, condition configuration, sizing, and flat linkage; only one fully accounted zero-fill placement is eligible. The bridge requires startup readiness and atomically admitted runtime work under its existing per-order action lock. A request acknowledgement means pending exchange confirmation, never an optimistic `HIDDEN` status. Confirmation restarts the existing reveal policy; a satisfied condition may reveal again subject to its normal hold/delay and admission rules. Manual rehide does not increment repricing history or reset anchor pacing.

### Hotpoint Origination and Decay

Authoritative newly committed fills from an opted-in strategy feed the
in-memory Hotpoint detector. A trigger must first acquire its per-product,
side, and price-bucket rate slot and cross runtime placement admission. After
Coinbase explicitly accepts the GTC limit, one database transaction inserts
the auto-placed root and its `order_execution_state` identity. The new root is
its own flat root, carries `auto_placed_by_hotpoint=true`, and always carries
`enable_hotpoint_replication=false` so fills cannot recursively cascade.

The exchange side effect necessarily precedes local commit. A local failure
therefore consumes the slot, requests a global pause, and is never retried as a
new placement. Startup reconstructs committed slots through required typed
persistence. Empty history is valid; unavailable or malformed history disables
Hotpoint origination for that process and prevents decay startup while the rest
of the engine continues. Persisted and runtime placement timestamps share Unix
epoch time, while detector fill-window timing remains monotonic.

The decay worker receives both identities in a typed candidate. It logs and
correlates by internal `client_order_id` but calls Coinbase only with the
exchange-assigned `order_id`. A response is classified as requested, rejected,
or indeterminate and never treated as terminal exchange truth; authenticated
observation and exact reconciliation own final status. This stage deliberately
adds no durable cancellation intent or recovered-fill Hotpoint replay.

### Stealth State and Exchange Truth

Stealth status is operational state, not display-only metadata:
- Exchange `OrderStatus.CANCELLED` and logical `StealthOrderStatus.CANCELLED` are different facts. Rehide/reprice consumes a confirmed zero-fill cancellation into `HIDDEN`; an external cancellation keeps the configured replacement behavior. Intentional project cancellation instead persists the logical stop and `operator_cancel_requested_at` before requesting withdrawal, superseding any rehide with `pending_rearm.return_to_hidden=false`. It retains live identifiers until authenticated terminal truth, using the same restart/reconciliation path.
- Follow-up admission is serialized with intentional cancellation under the source SID action lock, followed by the existing new-SID creation lock. The shared stop predicate also guards hotpoint origination; provisional-observation and exact-reconciliation ingest continues. Authoritative execution can change the outcome to `EXECUTED` without removing the durable stop. Existing children are not retroactively cancelled. The first committed action wins the cancellation/creation race.
- Ordinary `FILLED` and `CANCELLED` origination records one immutable final
  decision per `(source placement client_order_id, FollowUpKind)` in
  `terminal_follow_up_decisions`. Successful managed origination locks and
  validates the source/root ownership, inserts the hidden stealth child and
  flat pending `order_parent` child, consumes the cancellation replacement
  budget when applicable, and records the decision in one transaction.
  `FILLED` bypasses that cancellation cap. A transient persistence or hydration
  failure records no substitute decision and releases the disposable local
  claim for recovery. External terminal sources first receive a durable
  `externally_created` parent row, then receive `EXTERNAL_ORDER`.
- `HIDDEN`, `PENDING`, and `TRIGGERED` mean no live Coinbase placement should exist for that stealth order.
- `REVEALED` means a placement was submitted and may still be resting on the exchange. The active placement is tracked in `anchor_repricing_state_json.active_placement_client_order_id` and `active_exchange_order_id` when known.
- Every logical stealth `order_parent` row owns itself through
  `execution_owner_client_order_id`; each distinct reveal/move placement names
  its logical SID. External/unowned compatibility rows may leave it NULL.
  User-order status projection resolves this durable relation and updates the
  exact placement plus its validated owner in one database statement. The owner
  must exist, own itself, share the same flat strategy root, and agree with the
  accepted-placement index when that runtime evidence is available. A missing
  index does not block a pre-REST race. A failed guard retains exact placement
  truth where possible, pauses the runtime, and suppresses normal and hotpoint
  origination while compatibility observation/audit ingestion continues. Rearm
  uses the same operation with distinct placement/logical statuses.
- `anchor_repricing_state_json.pending_rearm` identifies one persisted cancellation awaiting authenticated exchange truth. It records both the internal placement `client_order_id` and source exchange `order_id`; `return_to_hidden` selects rearm (`true`, also the legacy default when absent) versus terminal cancellation (`false`). The matching placement `client_order_id` on an authenticated terminal event is the idempotency boundary.
- `ERROR` means exchange placement was rejected or acceptance could not be
  proven. It is terminal, excluded from active evaluation, and is never
  automatically resubmitted.
- A revealed order cannot become hidden again by local status mutation alone. The live exchange order must be cancelled, filled, moved/replaced, or reconciled closed before local state claims it is hidden. Intentional local CANCELLED may
  precede withdrawal, but must preserve exposure identifiers and pending intent.
- If an exchange cancel fails, keep the local state conservative and surface operator action. Do not clear the active exchange pointer and mark the order hidden as if the order were gone.
- A confirmed rearm sets `reveal_armed_at` only on the `REVEALED` to `HIDDEN` transition. Hidden anchor-price maintenance does not restart time-delay reveal policy.
- Once `reveal_armed_at` exists, each new reveal uses a fresh placement `client_order_id`, including orders with repricing disabled. The logical stealth ID and original root linkage stay unchanged; retired exchange client IDs are never reused after rehide.
- Hydrated or dropped-event rearm intents are recovered by the existing stealth reconciliation loop using an exact authenticated exchange-order lookup. `OPEN` reissues cancellation of that same exchange order; `CANCELLED` and `FILLED` return through the canonical order-event path. This completion path remains active when the broad startup/periodic drift auditor is disabled because it finishes a previously persisted exchange mutation rather than discovering unrelated drift.

### 3. Reconciliation Flow

Startup and periodic drift audit:
- Pull every page of exchange open orders via REST; malformed pagination,
  missing order IDs, and repeated cursors make the reconciliation unavailable.
- Pull the complete local `client_order_id`/status view through one narrow
  consumer-owned reader backed by the database adapter composed in `main.py`.
  The reconciliation modules contain no SQL, database import, writer, or
  connection lifecycle. The reader reuses the existing serialized database
  client for one statement snapshot.
- Classify the local open view by excluding terminal and pre-reveal stealth
  statuses.
- Diff into `unknown_to_local`, `open_on_exchange_terminal_locally`, `closed_on_exchange_open_locally`, `in_sync`.
- Startup accepts only an explicit Coinbase `orders` list plus successful local
  queries. Missing/malformed REST data, malformed local identity/status rows,
  duplicate normalized identities, or failed local reads produce no
  authoritative report and therefore cannot activate stealth decisions or the
  engine loop. An explicit empty `orders: []` is valid exchange truth.
- Owned closed-on-exchange/local-open and open-on-exchange/local-terminal
  contradictions are durably routed to exact execution reconciliation;
  exchange-only rows remain report-only.

Authoritative execution reconciliation:

- Persist immutable accepted placement identity immediately after Coinbase
  acceptance; missing identity for an exchange-open owned row fails startup.
- A first provisional observation for an externally created order initializes
  accepted price only from that observation's actual optional limit-price
  field. It never substitutes the parent projection's average price or a zero
  sentinel, so a price-less market observation retains a nullable venue price.
- Positive REST-verified limit terms remain required for limit reconciliation.
  The only price-less exception is a terminal, externally created, base-sized
  `MARKET` configuration whose accepted size exactly matches durable state and
  whose fills are all base-sized. Order type and nullable accepted price are
  part of the stable aggregate signature. Quote-sized or nonterminal market
  evidence retries; internal market ownership, changed size, a manufactured
  durable price, or quote-sized fill evidence quarantines and pauses. Market
  terms cannot be revised, and external fills are always accounting-only.
- Bracket fully paginated List Fills with two Get Order reads and retry if the
  aggregate changes during paging or any completeness check fails.
- Accept finite signed fill commission only when the stable Get Order
  `total_fees` aggregate is also finite, signed, and exactly matches the fill
  sum. A negative value is authoritative realized rebate evidence, not a
  prospective profitability credit.
- Preserve original strategy terms separately from current accepted venue
  terms. Only an externally created order with matching accepted Coinbase edit
  history may advance the current terms, and every advance is append-only
  audited; internal or unverifiable edits quarantine and pause.
- One operator-reviewed exception exists for an internally owned price-only
  edit that Coinbase now reports completely `FILLED` and settled. Review
  reuses the same bracketed Get Order/List Fills path, requires unchanged
  client/exchange/product/side/size and untouched managed local ownership, and
  freezes a digest over local identity, accepted edit history, stable order
  aggregate, and exact fill set. Confirmation repeats the read and requires
  the same digest before one transaction appends the revision audit and resets
  only that quarantine to `PENDING`/`NONE`.
- Reviewed recovery queues the existing reconciler with automation disabled.
  Exact fills and terminal strategy effects still use the canonical paths; a
  hidden follow-up may be committed, but the runtime remains `PAUSED`, so no
  Coinbase placement is admitted until a later explicit Resume.
- Insert exact fills, including signed commission, by unique `entry_id` and
  advance execution state in one transaction. Consumers receive only committed
  rows.
- The overlapping account-fill scan checks `entry_id` against `fill_ledger`
  before resolving ownership or requesting work. Already imported history does
  not reset a converged order to pending; unseen owned entries retain the same
  durable exact-reconciliation path.
- Require two identical complete terminal passes at least two seconds apart
  before lifecycle effects. Pending work, retries, quarantine, rearm, and
  effect acknowledgement are restart-visible.
- Quarantine contradictory identity or changed post-effect evidence and request
  a global pause. Recovered fills update accounting but do not replay Hotpoint
  automation.

All read-only calls through the shared Coinbase REST adapter use one exclusive,
thread-safe admission gate, so reconciliation workers cannot burst concurrent
REST reads. Successful responses consume the SDK-injected remaining/reset
headers: an exhausted budget closes admission until reset, while a response
without usable budget headers applies conservative inter-read spacing. HTTP
429 closes admission for the bounded `Retry-After`/rate-reset delay (or bounded
fallback), permits one serialized recovery probe, and retries at most twice.
Placement and cancellation mutations do not inherit this retry policy.

## Persistence Architecture

Canonical required-table definitions live in `database/order.py`:
- `order_parent`
- `terminal_follow_up_decisions`
- `stealth_orders`
- `stealth_placement_attempts`
- `stealth_lifecycle_outbox`
- `stealth_order_snapshots`
- `stealth_order_reveal_history`
- `stealth_order_lifecycle_history`
- `order_moves`
- `stealth_order_moves`
- `fill_ledger`
- `order_event_stream`
- `order_execution_state`
- `order_venue_revision_audit`
- `order_observation_audit`

The canonical set contains 15 required tables. The non-cascading
`stealth_lifecycle_outbox` carries the Stage 9.2B immutable transition envelope,
Stage 9.2D lease/retry/quarantine metadata, and Stage 9.2C's version-3 complete
event-time context. Creation, condition, placement, execution,
cancellation/rearm, terminal-child, and hydration-containment producers insert
rows in the same transaction as their canonical mutation. The runtime
dispatcher projects them after commit. The retired parallel
`ConditionalExecutionWrapper` and its exclusive `conditional_orders` table are
not part of the managed stealth reveal-condition lifecycle.

`database/schema.py::initialize_database_schema()` invokes those definitions
in dependency order, `verify_database_schema()` checks the required set,
`inspect_runtime_database()` rejects unknown public tables and returns
required-table row counts, and the fresh/existing verifiers apply their state
contracts. `REQUIRED_TABLES` exposes canonical names. Foreground
`scripts/deploy_runtime.sh` composes clean release validation, the clean-commit
reference-host performance gate, database-only bootstrap, canonical paused
`main` launch, and live dashboard health proof. Database mode defaults to
`fresh`; exact `existing` requires all canonical tables plus nonempty state and
proves required-table row counts are unchanged across the additive bootstrap.
The timing gate uses only the isolated test database and executes before
runtime-database bootstrap. `scripts/bootstrap_runtime_database.sh` remains the
database-only entry point. The destructive reset uses the same initialization
and required-table verification after dropping public tables, but is never
called by deployment automation. Direct reset-script execution then preserves
its best-effort authenticated candle backfill. The tool reports incomplete
history without changing successful required-schema recreation into reset
failure.

Analytics support tables are created lazily by their telemetry paths rather
than included in the required runtime bootstrap:
- `market_tick` (bounded live recorder through the market persistence adapter;
  public source plus nullable persisted execution target, and unconstrained
  numeric price/quote columns with conditional legacy widening)
- `market_candle_1m` (optional exact-decimal archival candles retained for
  future analysis; no current runtime reader)

Those two tables are the only non-runtime public tables allowed by either
deployment mode, and their existing rows do not determine trading-state mode.

## Dashboard and Operator Interface

`dashboard_server.py` defines an explicitly composed, authenticated WebSocket
transport behind a loopback-only listener. Its instance owns the listener,
event loop, retained daemon thread, authenticated principals,
connected/bootstrap-pending sockets, bounded state/ticker fanout, request-rate
windows, spread window, and periodic publication tasks. `main()` accepts only
an exact `DASHBOARD_SERVER_HOST=127.0.0.1` (also the default), reads integer
`DASHBOARD_SERVER_PORT` (default `8765`), constructs one
`OperatorAccessPolicy`, and passes all three explicitly to the transport.
Before that transport is constructed, `main.py` creates one required
`OperatorStaticAssets` adapter with the same policy;
the adapter verifies `dist/operator-console/index.html`, the Vite manifest,
and every referenced asset before the listener can bind. The transport imports
passively and receives that adapter, the state-publish interval,
`ExecutionCore`, and instance-owned `OperatorProjectionStore` from the
composition root. Listener bind failure or invalid/missing production assets
is a startup failure rather than a detached thread error. It receives no
orderbook, bridge, manager, persistence, or runtime-controller capability and
no longer configures `order.py` as a side effect. Direct script execution
exits with `python -m main` guidance.

The same loopback host and port serve ordinary HTTP requests and WebSocket
upgrades. `/` serves the verified unified console, immutable hashed assets are
served from the manifest, and `/healthz` reports only the loaded manifest digest
and asset count. Console assets require an allowed identity injected by
Tailscale Serve. WebSocket upgrades require that identity plus an exact HTTPS
Origin, then the transport reauthorizes the socket before registration. The
console opens one WebSocket against its same Tailscale HTTPS/WSS origin. A
separate random internal-health credential creates a status-only principal that
never joins browser fanout. See `CONFIGURATION.md` for the persistent Serve
route and setup contract.

Browser connections are capped at four. Compression is disabled, message size
and queue depth are bounded, text frames are required, and requests are limited
per authenticated principal. Bootstrap is a server-side gate rather than a
client convention. Browser capabilities exclude and server authorization
rejects `v1.runtime.pause` and `v1.runtime.shutdown`; the existing handlers stay
outside the remote-browser surface. Tailnet TCP `443` policy is the outer
identity boundary, while the application login/origin allowlists remain an
independent fail-closed layer. Funnel and direct non-loopback binds are not
supported.

The transport is started after passive stealth hydration and before startup
reconciliation. It is not registered as an ordinary stop hook: operator cancel
and guarded cleanup ingress remains reachable throughout `DRAINING`. The
composition root first completes or joins the canonical controller drain, then
stops the transport. Shutdown waits a bounded interval for active RPCs to emit
their terminal response before closing sockets, cancels periodic/fanout tasks,
clears instance state, and joins the retained thread. `OrderEngine` and
`PublicMarketDataComponent` receive only `DashboardExecutionProjectionSink`, a
narrow publication wrapper that does not expose transport commands or lifecycle.

`dashboard_server.py` accepts only the methods declared by
`OperatorRpcMethod` and `operator_api/schema.json`. One explicit dispatch map
includes a read-only canonical span-plan query and covers bootstrap, runtime
control, single/span creation, managed cancel/Rehide/move/reprice,
import/export, price/target/replacement-limit updates, active-order reads, and
guarded cleanup. It also exposes narrow execution-quarantine review and
digest-bound resolution methods; there is no generic unquarantine command.
Caller UUIDs correlate exactly one
terminal response; they do not provide generic idempotent replay. The adapter
passes the originating method to `operator_api.protocol` so only a
method-schema-valid handler result can be emitted as success. Notification
builders are regression-checked against their method-specific schemas without
adding validation work to the live ticker path.

Every operator mutation crosses an explicit typed `ExecutionCore` method.
Originating single, import, and span creation also cross its immutable
execution-product allowlist, so a public source alias or other unconfigured
instrument cannot reach the manager or exchange path. Single/span create,
import, Rehide, manual reprice, and move-revealed use the
`application_command` origination guard and require `RUNNING`. Price-condition,
root-target, and root-replacement-limit edits use the post-bootstrap
`application_maintenance` guard and are accepted in `RUNNING` or `PAUSED`.
Price-condition edits acquire affected execution-unit action locks in
deterministic order, then recheck child membership under the manager creation
lock; a child created in the snapshot-to-lock gap causes a release-and-retry.
Cancel and guarded cleanup use the `application_wind_down` category and remain
available through `DRAINING`. The retired generic
`v1.strategy.update_parent` method has no alias; the supported replacement
surface is the narrow `v1.strategy.update_replacement_limit` method.

Execution-quarantine review and resolution use a separate
`execution_recovery` guard that requires exactly `PAUSED`. Runtime status
publishes durable recovery health, and Resume fails closed while that storage
is unavailable, any recovery row remains unresolved, or a recovery operation
is in flight. A late-bound `ExecutionRecoveryBinding` resolves the composition
cycle between `ExecutionCore`/transport construction and the canonical
`OrderEngine` owner without creating a second implementation.

The unified TypeScript/Vite console is the sole mutation-capable browser client.
Hotpoint replication is an off-by-default per-strategy field; there is no
independent global kill switch or manager UI. The console provides
runtime/admission and lifecycle-delivery health,
execution-reconciliation blockers and reviewed price-edit recovery,
bounded market/log/in-flight state, active/all flat strategy families,
conservative unresolved-exchange-exposure classification, condition/sizing/
anchor/status monitoring, repricing and fee-regime telemetry, correlated
execution evidence, reviewed single/span creation, interventions, root
maintenance, backup/import, runtime/lifecycle recovery, and guarded cleanup.
New creation/import/span requests fail closed for cumulative-volume,
product-ratio, composite, and adaptive policies while persisted historical rows
remain projectable. Stage 6B completed the parity cutover and retired both
standalone HTML prototypes and their exclusive tests; see
`design_specs/OPERATOR_CONSOLE.md`.

Publication model:
- one instance-owned operator projection store retains only bounded direct
  order, position, engine-status, and log presentation state;
- every runtime/bootstrap/list/export/catch-up/periodic stealth publication
  reads a fresh detached manager-owned snapshot through `ExecutionCore`;
- the manager enriches that snapshot with one bulk parent read through its
  injected persistence port, after releasing its cache lock; parent-read
  failure returns the usable manager snapshot without enrichment;
- market metrics are read fresh from the composed tracker, and products come
  from the runtime catalog selected during startup rather than rereading
  `products.json` per request;
- `v1.projection.runtime` and `v1.projection.stealth_orders` notifications;
- `v1.market.ticker` and `v1.market.spread_snapshot` notifications; and
- JSON-safe serialization for Decimal/datetime payloads.

Client registration sends no uncorrelated fragments. The required
`v1.session.bootstrap` response supplies initial runtime, products,
capabilities, dashboard state, and enriched stealth projection before clients
enable mutations. Because bridge hydration precedes dashboard exposure and the
bootstrap reads the manager directly, there is no startup interval in which a
separate dashboard stealth cache can report an empty set. Batches and client
notifications are unsupported. The Python listener remains loopback-only; the
supported browser API is authenticated through private Tailscale Serve
HTTPS/WSS.

Operator product catalogs contain execution instruments only and include
`default_spot_product_id`. Ticker and spread projections use that execution
instrument as `product_id` and carry the actual Coinbase source separately as
`source_product_id`, allowing live previews to match order identity without
misstating quote provenance.

## Optional Cross-Venue Intelligence

`market_intel/` introduces external-venue signal aggregation:
- Venue mappings in `market_intel/venues.py`
- Ring-buffered aggregator in `market_intel/cross_venue_aggregator.py`

Current scope is intentionally narrow and fail-soft:
- no mutation of trading state
- consumers treat missing intel as no-signal fallback
- no supported operator client currently consumes these libraries

## Process Boundary Decision

Stage 9.4 retains one modular-monolith runtime process. Narrow in-process
interfaces, instance-owned state, and the durable lifecycle outbox make future
deployment extraction reviewable, but they do not establish an operational
need or a complete cross-process contract. The current deployment still has
one composition root, one startup/drain authority, and one supervised
`python -m main` child.

The lifecycle dispatcher is the first future extraction candidate because its
PostgreSQL leases, per-`client_order_id` ordering, retry/quarantine path, and
idempotent projection transaction already provide a durable handoff. It remains
in-process because worker liveness, readiness, exact-requeue wake-up,
supervision, health aggregation, and multi-process database-lock behavior are
not independent contracts today, and no measured load requires the extra
deployment unit. A dedicated database connection is a smaller future response
if serialized cursor contention is the first demonstrated problem. Stage 10.4
confirmed that the measured idle-delivery delay was removable with one shared
in-process post-commit wake hint while retaining the durable outbox poll; this
strengthens the no-split decision rather than creating an extraction trigger.
Stage 10.5 promotes the stable exact-workload measurements into a deploy-only
reference-host regression gate. That gate protects the current in-process
budgets but remains harness-owned and adds no production telemetry, SLI, or
process-extraction trigger.

Public market data is not process-ready despite its component boundary: its
ordered ticker worker synchronously calls strategy, continuity, anchor,
  projection, fee-signal, telemetry, and metrics consumers. The operator gateway
also remains in-process because request IDs are correlation-only and
authenticated remote access does not make mutation replay durable; remote
retry would still require durable command identity. Reconciliation participates in
startup readiness and direct repair routing. Authenticated ingestion, strategy
evaluation, order placement/cancellation, fill effects, and canonical order
lifecycle remain together under the authoritative execution owner.

Reconsider extraction only for measured contention, delivery lag, resource
pressure, an independent availability or trust-zone requirement, or justified
independent scaling or release cadence. Any future split must separately prove
bounded transport/backpressure, replay safety, liveness and supervision,
failure recovery, per-`client_order_id` ordering, database concurrency,
deployment rollback, and security. See
`design_specs/PROCESS_BOUNDARY_REASSESSMENT.md`.

## Known implementation boundaries

- A pre-reveal intentional stop persists the stealth row but still leaves the
  same-SID order_parent projection PENDING and omits the CANCELLED lifecycle
  event. This is a durable audit/projection gap, not an active reveal plan;
  startup reconciliation does not repair it.
- Pending rearm requires one fully accounted zero-fill placement. Multi-live
  exposure fails closed rather than treating hidden remaining_size as exposure.
- Span creation uses the existing per-order persistence transaction for each
  rung. It is resumable through deterministic IDs but is not one cross-rung
  database transaction; a runtime persistence failure can return `partial`.
- Cumulative-volume compatibility evaluation expects trade-volume fields that
  the ticker bridge does not supply and retains evaluator-lifetime limitations.
  Its presence in the factory is not evidence of correct live accumulation.

## Key Architectural Invariants

- `client_order_id` is the internal primary key across memory, DB, hooks, and logs.
- `order_id` is exchange-assigned and used for exchange-side lookup/reporting
  and raw endpoints that require it. The project Coinbase wrapper
  `cancel_order(client_order_id)` is the single-order cancellation exception
  because Coinbase accepts our client id there. That wrapper accepts only
  explicit `success: true` cancel evidence as success.
- Parent-child hierarchy is flat.
- Stealth state must not lie about live exchange placement.
- Cancel/re-entry, move, and repricing must share the same active-placement truth (`anchor_repricing_state_json`) instead of inventing a second exchange pointer.
- Single behavior path per concern (no duplicated parallel implementations).
- Hooks dispatch outside lock-critical sections where required to avoid lock-order deadlocks.

## Extension Rules

When adding a feature:
- choose one canonical write path and one canonical read path.
- follow `module_boundaries.toml`; do not add a reverse-zone import, broad
  injected capability, or reflection exception without architecture review.
- register new enums in `core/enums.py` instead of adding new literals.
- update dashboard request/response contracts in `API_REFERENCE.md`.
- verify UI -> dashboard handler -> bridge -> manager wiring exists for every new dashboard action.
- for stealth lifecycle changes, test both local state transition and the exchange-facing cancel/place/reconcile boundary.
- add/extend regression tests before shipping.

---

Last reconciled with checkout: 2026-11-26
