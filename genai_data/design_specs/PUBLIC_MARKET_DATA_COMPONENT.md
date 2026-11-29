# Design Spec: Public Market-Data Component

| Field | Value |
|---|---|
| Status | `ACCEPTED` |
| Operator approval | Stage 6.1 approved on 2026-11-29; later stages require separate approval |
| Checklist or objective | Modular-monolith checklist item 6 |
| Last evidence review | 2026-11-29 Stage 6.1 closeout, based on `614f97da` |
| Implementation | Stage 6.1 implemented and validated; stages 6.2 and 6.3 not authorized |

## Problem

The frozen item-6 reverse imports understate the ownership problem. Public
Coinbase connection lifecycle, raw envelope parsing, redundant-feed
deduplication, bounded ticker ingress, market decisions, telemetry, metrics,
and presentation currently run inside `OrderEngine`. Moving only the five
imports would satisfy static direction while preserving the wrong owner.

The embedded telemetry path also performs lazy DDL and INSERT transactions
synchronously under the engine ticker lock. Process-wide metrics and recorder
singletons hide runtime ownership, and concurrent historical replay can replace
a newer live latest-price marker with older evidence.

## Evidence From the Reviewed Checkout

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

Checklist item 6 will be delivered in separately reviewed stages. Stage 6.1
creates the instance-owned state and persistence foundation without moving
public-feed ownership. Stage 6.2 will perform the actual ownership extraction.
Stage 6.3 will separately review public continuity and redundant-feed
deduplication semantics.

Completing Stage 6.1 does not complete checklist item 6.

## Ownership and Invariants

- `main.py` constructs one `MarketMetricsTracker`, one `MarketTickRecorder`,
  and one concrete market-data persistence adapter for the canonical runtime.
- During Stage 6.1, `OrderEngine` remains the temporary ticker-ingress and
  ticker-side-effect owner. It receives the explicit instances and has no
  service-locator or singleton fallback.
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
WebSocket connection path. This stage requires a refreshed focused search,
blast-radius review, and operator approval.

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

## Resolved Implementation Decision

During implementation, a realistic replay regression proved that naive stored
UTC datetimes were interpreted in the host timezone and could appear newer than
live evidence. The operator approved treating those database values explicitly
as UTC. Aware timestamps retain their supplied timezone.

## Implementation Mapping

- Composition: `main.py::build_application_runtime`
- State: `business/market_metrics.py::MarketMetricsTracker`
- Bounded telemetry: `business/market_tick_recorder.py::MarketTickRecorder`
- Contract: `business/market_data_ports.py::MarketDataPersistence`
- SQL adapter:
  `database/market_data_persistence.py::DatabaseMarketDataPersistenceAdapter`
- Temporary ingress owner:
  `core/order_engine.py::OrderEngine.generate_process_event_worker`
- Dashboard reader: `dashboard_server.py::_build_market_metrics_payload`
- Regression coverage: `tests/regression/test_market_metrics_tracker.py`,
  `tests/regression/test_market_tick_recorder.py`,
  `tests/regression/test_execution_core_contract.py`, and
  `tests/regression/test_user_channel_patch_dispatch.py`
