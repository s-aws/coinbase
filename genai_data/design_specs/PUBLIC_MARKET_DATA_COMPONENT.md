# Design Spec: Public Market-Data Component

| Field | Value |
|---|---|
| Status | `ACCEPTED` |
| Operator approval | Stages 6.1 and 6.2 approved on 2026-11-29; Stage 6.3 requires separate approval |
| Checklist or objective | Modular-monolith checklist item 6 |
| Last evidence review | 2026-11-29 Stage 6.2 closeout, based on `05a6dede` |
| Implementation | Stages 6.1 and 6.2 implemented and validated; Stage 6.3 not authorized |

## Problem

The frozen item-6 reverse imports understated the ownership problem. At the
reviewed baseline, public Coinbase connection lifecycle, raw envelope parsing,
redundant-feed deduplication, bounded ticker ingress, market decisions,
telemetry, metrics, and presentation all ran inside `OrderEngine`. Moving only
the five imports would have satisfied static direction while preserving the
wrong owner.

The embedded telemetry path also performed lazy DDL and INSERT transactions
synchronously under the engine ticker lock. Process-wide metrics and recorder
singletons hid runtime ownership, and concurrent historical replay could
replace a newer live latest-price marker with older evidence.

## Evidence From the Reviewed Baseline

- `core/order_engine.py::OrderEngine.on_message` owns public envelope parsing,
  payload deduplication, and ticker enqueue.
- `core/order_engine.py::OrderEngine.generate_process_event_worker` owns the
  ticker side-effect order and invokes telemetry while holding `ticker_lock`.
- `core/order_engine.py::OrderEngine._run_websocket_connection` is the single
  mechanical connection path shared by public and private feeds.
- `business/market_tick_recorder.py` directly owned DDL, INSERT, retention SQL,
  shared database lookup, and a process singleton.
- `business/market_metrics.py` directly constructed database access for
  warm-load and exposed a process singleton.
- `module_boundaries.toml` assigned five reverse imports to checklist item 6.
- Repository-graph task routing reported the same market-data persistence and
  direct-venue ownership debt. Current code and tests remain the evidence for
  implementation.

## Accepted Decision

Checklist item 6 was delivered in separately reviewed stages. Stage 6.1
created the instance-owned state and persistence foundation without moving
public-feed ownership. Stage 6.2 performed the actual ownership extraction.
Stage 6.3 would separately review public continuity and redundant-feed
deduplication semantics if approved.

Stages 6.1 and 6.2 are complete, which completes checklist item 6. Stage 6.3 is
a separately gated behavioral review and is not required to make the ownership
boundary truthful.

## Ownership and Invariants

- `main.py` constructs one `PublicMarketDataComponent`, one
  `MarketMetricsTracker`, one `MarketTickRecorder`, and one concrete
  market-data persistence adapter for the canonical runtime.
- `PublicMarketDataComponent` owns public connection fan-out, envelope parsing,
  redundant-payload deduplication, bounded queues and recovery markers, latest
  ticker state, ordered ticker side effects, metrics, telemetry, and public-feed
  health.
- `OrderEngine` owns the single authenticated private connection,
  `UserFeedProcessor`, order lifecycle, and execution effects. It has no public
  subscription, parser, deduplicator, ticker queue, ticker cache, recorder, or
  metrics state.
- Public and private owners use one external mechanical
  connect/subscribe/poll/disconnect runner. Retry, generation, continuity, and
  business policy remain with their respective owners.
- The dashboard receives a snapshot callable. It cannot discover or mutate the
  tracker through a global getter.
- `DatabaseMarketDataPersistenceAdapter` owns all `market_tick` SQL, lazy DDL,
  cursor use, and transaction boundaries.
- The recorder owns one bounded telemetry queue, one writer, one retention
  worker, its throttle, lifecycle, and process-local health counters.
- Telemetry remains best effort and is not order, strategy, fill, or stealth
  lifecycle truth.
- No order identity is introduced. `client_order_id` remains the only internal
  order identity and exchange `order_id` remains exchange-facing only.
- Existing module locks and the shared `PostgresDB` cursor lock remain in force.

The Stage 6.1 temporary engine ownership described in its historical contract
below was intentionally retired by Stage 6.2.

## Stage 6.1 Contract

Ticker processing performs only a bounded non-blocking recorder submission.
The recorder accepts at most one candidate per product per configured interval.
Acceptance means queued, not committed. Its worker performs the existing lazy
DDL and one-row INSERT transactions. A full queue or database failure drops
telemetry only and increments health counters.

The retained persistence behavior is:

- host receipt time stored in the existing naive UTC `TIMESTAMP` column;
- history and retention cutoffs converted to naive UTC before comparison, so
  PostgreSQL session timezone cannot shift the selected interval;
- at most one submitted sample per second per product by default;
- seven-day retention by default;
- one independent transaction for DDL, each INSERT, and each retention pass;
- a short-lived independent database connection for the startup history SELECT
  so replay cannot occupy the execution client's cursor lock;
- missing table, unavailable database, malformed historical row, or replay
  failure starts metrics empty without blocking readiness.

Historical replay can add older samples to rolling buckets but cannot replace a
newer live product price or `as_of` marker. Because `market_tick.ts` stores UTC
in a PostgreSQL `TIMESTAMP`, replay attaches UTC explicitly to returned naive
datetimes before conversion; host timezone cannot shift bucket identity.
`MARKET_METRICS_WINDOWS` and both standard and Fibonacci presets remain
unchanged.

## Failure and Recovery Semantics

- Recorder worker and retention exceptions are logged and counted, never
  propagated to ticker processing.
- Queue saturation is explicit telemetry loss; there is no unbounded retry or
  spill to trading queues.
- Recorder stop is sticky, idempotent, and uses bounded joins. Start after stop
  is rejected.
- Recorder startup remains fail-soft as before. Engine startup continues with
  telemetry disabled if worker activation fails.
- Metrics warm-load remains asynchronous and fail-soft. Live ticker recording
  remains usable regardless of history availability.
- The writer uses the existing shared runtime database client, preserving its
  serialized cursor and transaction behavior. A dedicated long-lived market
  connection is deliberately deferred because it would add connection
  lifecycle and failure semantics not required by this stage.

## Stage 6.1 Scope

- Explicit tracker and recorder composition.
- Consumer-owned market persistence protocol and concrete PostgreSQL adapter.
- Bounded asynchronous tick persistence and health counters.
- Timestamp-monotonic latest-price hydration.
- Explicit dashboard metrics-reader injection.
- Tests, living documentation, boundary baseline, and repository-graph updates.

## Stage 6.1 Non-Goals

- Moving public sockets, parsing, deduplication, ticker queues, or ticker worker
  ownership out of `OrderEngine`.
- Changing public reconnect, readiness, strategy continuity, or replica
  deduplication behavior.
- Splitting the execution projection interface.
- Changing `market_tick` or trading schemas.
- Removing or changing `market_candle_1m`, operator candle backfill,
  deployment, bootstrap, or reset behavior.
- Adding UI controls, CLI commands, processes, durable messaging, or exchange
  activity.

## Later Separately Approved Stages

### Stage 6.2: ownership extraction

Introduce an instance-owned public market-data component; move public
connections, parsing, replica deduplication, bounded ingress, ticker processing,
metrics, telemetry, and health into it; retain private authenticated-feed and
order-lifecycle ownership in `OrderEngine`; and keep one shared mechanical
WebSocket connection path. The operator approved this stage after a refreshed
focused search and blast-radius review; it is implemented and validated.

### Stage 6.3: continuity and deduplication semantics

Review per-connection sequence/heartbeat health, short-window cross-replica
deduplication, and aggregate gap handling separately. A single redundant
connection gap must not silently become a strategy-wide continuity reset
without evidence that aggregate feed continuity was lost.

## Alternatives Rejected

- Removing only the frozen imports: produces a graph-compliant but false
  ownership boundary.
- Moving SQL behind an adapter while retaining synchronous calls: preserves the
  database-latency hazard in the ticker decision path.
- Giving the recorder or dashboard a global getter: retains hidden process
  ownership.
- Giving market telemetry a dedicated database connection in Stage 6.1: expands
  connection lifecycle and outage behavior without being necessary to remove
  ticker-path blocking.
- Combining public-feed continuity changes with ownership extraction: obscures
  exchange-semantic behavior changes inside a structural refactor.

## Acceptance Criteria

Stage 6.1 is complete only when:

1. Market metrics and recorder state are explicitly constructed and injected.
2. Market-data business modules contain no database imports or SQL.
3. Ticker handling performs no database transaction.
4. Recorder queue saturation and persistence failure are bounded, observable,
   and cannot raise into ticker processing.
5. Historical replay cannot regress a newer live latest-price marker.
6. Dashboard metrics use the injected reader and preserve the wire shape.
7. The item-6 boundary debt contains only the two temporary engine-to-market
   imports retained for Stage 6.2.
8. The complete local non-external test gate, changed-Python compilation,
   `git diff --check`, and repository-graph build/check pass.
9. The implementation, tests, living documentation, graph, and one-line task
   commit are reconciled.

## Stage 6.1 Closeout

All nine Stage 6.1 acceptance criteria are satisfied. The complete local
non-external gate passed 1,881 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation and `git diff --check` passed. The
repository graph validates 432 files, 8,840 symbols, 1,536 indexed tests, and
202 semantic records with no parse findings or fatal errors. The executable
boundary is five reverse imports, zero runtime import cycles, 23 broad
constructor capabilities, and six reflection signatures; only the two
temporary `OrderEngine` market-data imports remain in item 6.

No production database, exchange activity, deployment behavior, candle
backfill, or public-feed continuity semantics changed. Returning this spec to
`ACCEPTED` records that no implementation stage is active; it does not approve
Stage 6.2 or Stage 6.3.

That final sentence records the Stage 6.1 approval boundary at its closeout.
Stage 6.2 was subsequently reviewed and approved under the same workflow.

## Stage 6.2 Contract

The ownership extraction preserves the established public data path rather
than redesigning it:

1. The public component claims a raw event before attaching socket-local
   envelope metadata, preserving cross-replica payload identity.
2. A full bounded ticker queue retains the newest candidate by Coinbase
   envelope time and carries exact inherited per-product reset counts.
3. Ticker effects retain their order: continuity reset, strategy publication,
   stale-invalidation suppression, latest cache, ticker/spread projection,
   recorder, metrics, fee-volume signal, and due anchor repricing.
4. Public SDK retry remains factory-owned. Private SDK retry remains disabled;
   `OrderEngine` retains generation fencing and its reconnect/backoff loop.
5. Required public worker activation completes before runtime readiness. Market
   recorder activation and metrics replay remain fail-soft and do not wait for
   a first connection, subscription, snapshot, or replay completion.
6. Shutdown publishes engine quiesce first, then stops public production before
   the stealth bridge, and stops the private execution feed only with final
   engine cleanup. This keeps authenticated execution updates available during
   stealth drain while preventing new public strategy evidence.
7. `engine_status.threads_active` reports engine-private connections and
   workers only. Public-feed process health is component-owned and is not
   silently folded into the existing operator wire field.
8. Lifecycle, queue, deduplication, and ticker state are instance-owned. Stop is
   sticky; a stopped or partially failed component cannot publish readiness or
   activate later workers.

The shared external runner is deliberately mechanical. It does not select
channels, own retries, interpret messages, mutate strategy state, or decide
readiness. This avoids parallel connection implementations without creating a
new cross-domain owner.

## Stage 6.2 Scope

- Add the instance-owned public market-data lifecycle component.
- Split public market strategy/projection and WebSocket construction ports from
  execution projection and private client construction.
- Extract one common mechanical WebSocket connection runner.
- Make subscription roles explicit at composition and remove legacy role
  partitioning from `OrderEngine`.
- Reconcile startup, shutdown, status accounting, logging ownership, tests,
  living documentation, dependency baseline, and repository graph.

## Stage 6.2 Non-Goals

- No public sequence, heartbeat, reconnect, aggregate-gap, or deduplication
  semantics change; those remain Stage 6.3.
- No change to ticker side-effect order, stealth strategy policy, fee policy,
  schema, telemetry retention, operator JSON-RPC shape, or UI.
- No process split, durable market bus, CLI command, deployment/bootstrap/reset
  change, candle-backfill change, production database action, or exchange
  activity.
- No removal of `EventBridge`; it remains a compatibility wrapper, while the
  canonical component owns `EventProcessor` directly.

## Stage 6.2 Acceptance Criteria

Stage 6.2 is complete only when:

1. `OrderEngine` contains no public connection, parsing, deduplication, ticker
   queue/cache, metrics, or recorder ownership.
2. The public component owns exactly those responsibilities through explicit
   instance dependencies and exposes detached metrics/ticker/health snapshots.
3. Public and private connections share one mechanical runner while retaining
   their existing owner-specific retry and failure semantics.
4. Readiness follows successful required worker activation across both owners,
   and partial startup or concurrent stop cannot revive either owner.
5. Shutdown order preserves the private execution feed through bridge drain and
   stops public production first.
6. Ticker ingestion, overflow recovery, deduplication, side-effect ordering,
   telemetry failure policy, and strategy behavior remain regression-covered.
7. The item-6 reverse-import debt is empty and the boundary baseline does not
   widen cycles, broad capabilities, or reflection debt.
8. The complete local non-external test gate, changed-Python compilation,
   `git diff --check`, and repository-graph build/check pass.
9. Implementation, tests, living documentation, graph, and one-line task
   commit are reconciled.

## Stage 6.2 Closeout

All nine Stage 6.2 acceptance criteria are satisfied. The canonical runtime now
has distinct public-market and private-execution owners joined only by explicit
strategy/projection ports and the shared mechanical WebSocket runner. The
executable boundary is three reverse imports, zero runtime import cycles, 19
broad constructor capabilities, and five reflection signatures; item 6 is
empty and remains as a regression sentinel.

The mandatory regression gate passed 1,129 tests with 17 skipped. The complete
local non-external gate passed 1,887 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation and `git diff --check` passed. Repository
graph build/check reported 435 files, 8,894 symbols, 1,543 indexed tests, and
203 semantic records with no parse findings, fatal errors, or mismatches.

No production database, exchange activity, deployment behavior, candle
backfill, public continuity semantics, or operator wire shape changed. The
separately reviewed status-count and shutdown-order changes are the only
intentional runtime observability/lifecycle differences. Stage 6.3 remains
unapproved and independently gated.

## Resolved Implementation Decision

During implementation, a realistic replay regression proved that naive stored
UTC datetimes were interpreted in the host timezone and could appear newer than
live evidence. The operator approved treating those database values explicitly
as UTC. Aware timestamps retain their supplied timezone.

## Implementation Mapping

- Composition: `main.py::build_application_runtime`
- Public owner: `business/public_market_data.py::PublicMarketDataComponent`
- Shared mechanical connection path:
  `external/websocket_connection.py::run_websocket_connection`
- Public contracts: `business/market_data_ports.py`
- Private connection contracts: `core/execution_ports.py`
- State: `business/market_metrics.py::MarketMetricsTracker`
- Bounded telemetry: `business/market_tick_recorder.py::MarketTickRecorder`
- Contract: `business/market_data_ports.py::MarketDataPersistence`
- SQL adapter:
  `database/market_data_persistence.py::DatabaseMarketDataPersistenceAdapter`
- Private execution owner: `core/order_engine.py::OrderEngine`
- Dashboard reader: `dashboard_server.py::_build_market_metrics_payload`
- Regression coverage: `tests/regression/test_market_metrics_tracker.py`,
  `tests/regression/test_market_tick_recorder.py`,
  `tests/regression/test_public_market_data_component.py`,
  `tests/unit/test_order_engine_ticker_ingress.py`,
  `tests/regression/test_redundant_public_ticker_fanout.py`,
  `tests/regression/test_execution_core_contract.py`, and
  `tests/regression/test_user_channel_patch_dispatch.py`
