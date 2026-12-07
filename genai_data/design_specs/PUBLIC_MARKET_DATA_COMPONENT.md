# Design Spec: Public Market-Data Component

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Stages 6.1, 6.2, 6.3A, 6.3B, and the complete Stage 6.3C boundary approved on 2026-11-29; precision, public-ticker numeric admission, product-routing/telemetry-identity, public-ticker structural-admission, crossed-quote, and fresh-database warm-load amendments approved on 2026-11-30 |
| Checklist or objective | Modular-monolith checklist item 6 |
| Last evidence review | 2026-11-30 fresh-database warm-load, lazy-storage locking, telemetry, startup, deployment-schema, and regression review based on `5dfa45c9` |
| Implementation | Stages 6.1, 6.2, 6.3A, 6.3B, and 6.3C plus the precision, numeric-admission, product-routing, structural-admission, crossed-quote, and fresh-database warm-load amendments implemented |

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
Stage 6.3 was split into independently gated observation, deduplication, and
aggregate-continuity stages. Observation-only Stage 6.3A, connection-aware
Stage 6.3B, and aggregate-continuity Stage 6.3C are implemented. The ownership
boundary was already truthful after Stage 6.2; Stage 6.3C adds the separately
approved strategy-safety behavior.

## Ownership and Invariants

- `main.py` constructs one `PublicMarketDataComponent`, one
  `MarketMetricsTracker`, one `MarketTickRecorder`, and one concrete
  market-data persistence adapter for the canonical runtime.
- `PublicMarketDataComponent` owns public connection fan-out, envelope parsing,
  short-window redundant-event correlation, bounded queues and recovery
  markers, latest ticker state, ordered ticker side effects, metrics,
  telemetry, and public-feed health.
- `CrossReplicaEventCorrelator` owns bounded process-local occurrence cohorts.
  Channel plus event payload is the normalized hash identity; replica and
  generation identify sources inside a cohort and are not hash inputs.
- `PublicFeedHealthTracker` owns one fixed replica record per configured public
  worker. It observes per-open generations, envelope sequences, heartbeat
  counters, message age, and bounded anomaly counters under one lock. Its
  snapshots and logs are diagnostics only.
- `AggregatePublicFeedContinuityTracker` separately owns one bounded union-
  liveness clock across configured public heartbeat and ticker envelopes. It
  has no reconnect authority and does not reinterpret passive counter gaps.
- `MarketContinuityBoundary` is the shared immutable domain value. It keeps
  locally proven queue-loss counts separate from unknown-count aggregate feed
  blindness and rejects contradictory cause/evidence combinations.
- `OrderEngine` owns the single authenticated private connection,
  `UserFeedProcessor`, order lifecycle, and execution effects. It has no public
  subscription, parser, deduplicator, ticker queue, ticker cache, recorder, or
  metrics state.
- Public and private owners use one external mechanical
  connect/subscribe/poll/disconnect runner. Retry, generation, continuity, and
  business policy remain with their respective owners.
- The dashboard receives a snapshot callable. It cannot discover or mutate the
  tracker through a global getter.
- `ProductConfiguration` owns the one-hop symbol contract. `spot` and
  `derivatives` are exact execution products; each has exactly one public
  source, itself unless `ticker_to_trading` supplies an exceptional source.
  Public and private subscriptions use those distinct sets, and startup
  validates the union before any worker can launch.
- Market evidence is target-keyed for strategy, metrics, fee signals, and
  operator presentation while retaining its public source as provenance.
  Originating execution commands accept configured execution products only.
- `DatabaseMarketDataPersistenceAdapter` owns all `market_tick` SQL, lazy DDL,
  conditional legacy numeric-typmod removal, cursor use, and transaction
  boundaries. Storage preparation is isolated from the shared order cursor.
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
- a short-lived independent database connection for lazy storage preparation,
  so a legacy-table lock wait cannot occupy the execution client's cursor;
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

The separately approved 2026-12-06 WebSocket-resilience amendment makes every
public replica owner process-lifetime: after the SDK/mechanical runner returns
or raises, it constructs a fresh client and retries with capped exponential
backoff until shutdown. Aggregate continuity freshness is independently
watched. One replica loss has no strategy effect while union evidence remains
fresh; total blindness marks the public feed unavailable. The bridge then
defers only non-time reveal conditions, market-derived reveal pricing, and
anchor repricing. Pure time conditions with configured limits remain eligible,
and the first subsequent usable configured envelope reopens the gate before
dispatch. Bounded health is published through the existing operator projection.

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
- Row writes and retention use the existing shared runtime database client,
  preserving its serialized cursor and transaction behavior. Storage
  preparation uses one short-lived independent client; a dedicated long-lived
  market connection remains deferred because it would add connection lifecycle
  and failure semantics not required here.

## Separately Approved Market-Tick Precision Amendment

The 2026-11-30 focused review found that the retained `NUMERIC(16,2)` schema
irreversibly rounded a configured product whose price increment is `0.0001`.
The separately approved correction is intentionally telemetry-only:

- New `price`, `best_bid`, and `best_ask` columns use unconstrained PostgreSQL
  `NUMERIC`; the float-origin live pricing contract is not converted to exact
  decimal arithmetic.
- Lazy preparation inspects the exact three PostgreSQL column typmods and runs
  one combined `ALTER TABLE` only for a legacy fixed-scale table. Existing
  rounded values are preserved but cannot be reconstructed.
- Preparation uses a short-lived independent database connection. Its first
  legacy migration may wait for a PostgreSQL table lock and drop bounded
  telemetry, but cannot hold the shared order-persistence cursor.
- Recorder admission rejects non-finite or non-positive prices and non-finite
  timestamps. Invalid optional bid/ask values become null without discarding a
  valid price observation.
- Live and warm-loaded metrics reject non-finite evidence. Warm-load remains
  asynchronous, timestamp-monotonic, and fail soft.
- Required runtime bootstrap, deployment/reset behavior, order/strategy
  authority, UI/API/protocol shapes, ticker side-effect ordering, and the
  separate ticker-to-trading-product hydration-key question are unchanged.

Implementation evidence: fake and isolated-PostgreSQL regression coverage
proves fresh unconstrained creation, conditional legacy migration, preserved
rounded history, four-decimal forward storage, independent preparation,
single-owner concurrency, incompatible-schema failure, and finite-only metrics.
The complete local non-external gate passes 2,018 tests with 17 skipped and 11
external tests deselected. Changed-Python compilation, diff check, and the
372-file/8,824-symbol/1,638-test/207-semantic-record graph build/check pass.

## Separately Approved Product-Routing and Telemetry-Identity Amendment

The 2026-11-30 focused review found that the dormant
`ticker_to_trading` feature was only applied to live strategy/metric effects.
Order creation, public/private subscriptions, catalog fetches, operator
presentation, persisted ticks, warm hydration, and lifecycle auditing used
incompatible identities. Re-enabling `BTC-USD -> BTC-USDC` would therefore have
made the strategy look for a different product than the one the operator could
create, while restart hydration rebuilt a third view.

The approved correction defines one direct contract:

- `spot` and `derivatives` contain exact execution instruments. They feed the
  private user subscription, operator order catalog, order admission, and
  exchange placement unchanged.
- `ticker_to_trading` is a public-source-to-execution-target exception. Every
  target must be configured for execution, every target has at most one source,
  a non-identity source cannot simultaneously be an execution product, and
  chains or suffix inference do not exist. Absence means identity routing.
- Startup fetches the union of source and execution products, preserves the
  configured lists when refreshing `products.json`, and aborts when Coinbase
  reports any required product missing, disabled, or without an affirmative
  enabled state. A transient remote failure may use only a complete enabled
  cached union.
- `default_spot_product_id` affects only initial operator selection. The
  tracked catalog exposes both `BTC-USDC` and `BTC-USD`, defaults to
  `BTC-USDC`, and never silently substitutes either instrument.
- `ExecutionCore` owns the immutable execution-product allowlist for all
  single, imported, and span roots. Public aliases cannot bypass the operator
  catalog. Children inherit their already-admitted exact product.
- Public ticker strategy/anchor calls retain source input so the bridge's one
  resolver remains authoritative. Metrics, adaptive volume, and operator
  `product_id` use the resolved target. Operator ticker/spread payloads add
  `source_product_id` so the UI can match an order without falsifying venue
  provenance.
- `market_tick.product_id` remains the public source. Additive nullable
  `trading_product_id` freezes the route selected when the observation was
  recorded. New rows always populate both. Warm replay and lifecycle auditing
  prefer the persisted target; legacy rows with no target remain keyed by their
  source rather than being relabeled by current configuration.
- The optional candle backfill defaults to public source IDs; explicit CLI
  product arguments remain exact operator scope. Fee diagnostics and order
  validation continue to use execution products.

CDE instruments remain identity-routed. CDE funding, collateral, settlement,
and balance conversion are account concerns and are deliberately not encoded
in product-symbol routing. Trading schema, order/fill identity, Coinbase order
requests, public retry/continuity policy, deployment bootstrap, destructive
reset, ticker structural admission, and crossed-quote policy are unchanged.
`market_tick` remains lazy optional telemetry, so its additive column is not a
required deployment-schema table.

Acceptance coverage proves topology validation, split subscriptions, catalog
union preservation, missing/disabled fail-close behavior, execution-only
origination, non-identity ordered ticker effects, dual-identity persistence,
legacy-compatible history reads, target-key warm replay, source-aware audit
correlation, operator protocol/UI provenance, and source-scoped candle
backfill without external I/O.

Implementation evidence: the exact regression gate passes 1,236 tests with 17
skipped. The complete local non-external gate passes 2,049 tests with 17 skipped
and 11 external tests deselected. Changed-Python compilation, JSON parsing,
tool-capability digest validation, and `git diff --check` pass. Repository-graph
build/check reports 373 files, 8,896 symbols, 1,658 indexed tests, and 208
semantic records with no parse findings, fatal errors, history-snapshot errors,
or mismatches.

## Separately Approved Public-Ticker Numeric-Admission Amendment

The 2026-11-30 focused review found that positivity checks happened after
strategy publication. A positive infinity could therefore reach continuous
condition evaluation, the shared market cache, anchor repricing, or adaptive
fee state before the recorder and metrics finite guards rejected it. Malformed
numeric text could also raise during later projection conversion and terminate
the sole ticker worker after strategy had already consumed the row.

The approved correction is one field-level admission step before the first
per-ticker side effect:

- `price`, `best_bid`, and `best_ask` admit only finite nonnegative values;
  zero retains its established unavailable sentinel meaning, and negative or
  unusable present values become `0.0`.
- `volume_24_h` admits only finite nonnegative values; unusable present values
  become `0.0`.
- Missing fields retain the established unavailable behavior and are not
  reported as malformed. Boolean, overflowing, malformed, `NaN`, infinite,
  and negative present values are counted by fixed per-field health counters.
- Raw Coinbase events remain unchanged for cross-replica correlation and
  bounded queue recovery. Sanitization occurs after dequeue, and one sanitized
  payload is used by strategy publication, latest-ticker state, and anchor
  repricing. Already parsed values feed projection, telemetry, metrics, and
  adaptive volume in the existing order.
- The stricter `safe_finite_float` helper is additive. Legacy `safe_float`
  behavior is unchanged. The bridge snapshot builder applies the same finite
  boundary to its retained compatibility entrypoint, while `FeeManager`
  preserves last-known-good volume state when a caller supplies unusable
  evidence.
- Diagnostics warn only on the first occurrence of each fixed field and cannot
  reject ordered evidence. Counters retain all occurrences in component
  health.

There is deliberately no new continuity cause and no whole-ticker rejection.
The sanitized ticker still enters the ordered strategy lane: zero price makes
price truth unknown and resets only price continuity; zero bid or ask does the
same for spread continuity. Valid sibling fields remain usable, fixed time
conditions still observe the real ticker occurrence, and anchor policy retains
its existing valid-reference fallback. A product-wide boundary would discard
truthful sibling evidence and reset unrelated holds.

Structural ticker-envelope validation is not part of this amendment. A
non-dictionary row, missing product identity, or malformed `tickers` container
still requires a separately reviewed attribution and continuity policy.
Finite-but-crossed quotes (`best_bid > best_ask`) likewise remain a separate
quote-coherence decision. No reconnect, retry, deduplication, queue recovery,
stale-event, database/schema, deployment, reset, order-identity, UI/API, or
exchange behavior changes here.

Implementation evidence: focused formatter, fee-regime, scheduler-compatibility,
order-engine ingress, and public-component tests prove finite conversion,
independent field sanitization, valid-sibling progress, worker survival,
last-known-good adaptive volume, and diagnostics. The complete local
non-external gate passes 2,036 tests with 17 skipped and 11 external tests
deselected; the exact regression gate passes 1,224 tests with 17 skipped.
Changed-Python compilation, diff check, and the
373-file/8,844-symbol/1,647-test/208-semantic-record repository-graph
build/check pass.

## Separately Approved and Implemented Public-Ticker Structural-Admission Amendment

The 2026-11-30 focused review found that the numeric boundary still assumed a
dictionary event, list `tickers` container, dictionary row, and usable product
identity. A missing container or non-dictionary row could therefore terminate
the sole ticker worker. A missing identity raised after some sibling effects
could already have occurred, while an empty identity entered latest-ticker
state under `""` and an unconfigured identity reached strategy publication.
The aggregate liveness clock also accepted any ticker envelope with a list
`events` container before proving that it contained structurally usable ticker
evidence.

The approved contract adds one pre-queue structural admission path:

- Raw JSON event values remain authoritative occurrence identities and cross
  the existing short-window correlator before filtering. Its input contract
  includes non-mapping JSON so identical malformed copies from redundant
  replicas still form one occurrence.
- A ticker event must be a dictionary, `tickers` must be a list, and each
  admitted row must be a dictionary with a nonempty, whitespace-exact product
  ID present in the component's configured public-source allowlist.
- Valid configured siblings retain their wire order. Rejected siblings never
  reach strategy, cache, projection, telemetry, metrics, fee, or anchor
  consumers. Numeric admission remains the next independent boundary for
  structurally valid rows.
- `PublicTickerStructureFault` owns the fixed diagnostic vocabulary and
  process-local counters. Diagnostics warn once per category, count every
  occurrence, and cannot suppress control evidence.
- Any malformed or unassignable ticker structure creates an unknown-count
  `PUBLIC_TICKER_STRUCTURE_INVALID` boundary affecting every configured public
  source. No exact event count is claimed because intended attribution is not
  provable. An unconfigured but well-formed ID is also fail-closed: it violates
  the exact subscription topology and cannot silently become strategy input.
- A mixed event carries the boundary before its surviving rows. When no row
  survives, an empty `tickers` control event carries the same boundary without
  becoming a market snapshot. The established ingress lock, newest-envelope
  recovery, bridge mapping, and stealth FIFO preserve and merge it with blind
  or exact queue-loss evidence.
- A structurally unusable ticker envelope does not advance the authoritative
  aggregate liveness clock. A mixed envelope with at least one configured row
  remains usable while carrying its separate structural boundary. Empty event
  or ticker lists retain their prior no-op liveness semantics because the
  checkout has no authoritative evidence that Coinbase forbids them.

The sole worker deliberately does not gain a broad exception loop. Admission
makes every venue-controlled structural shape safe before enqueue. Unexpected
strategy, projection, telemetry, persistence, metrics, fee, or anchor defects
can occur after partial ordered effects and must remain loud rather than being
misclassified as a venue structure fault. Public SDK retry/reconnect ownership
also remains unchanged; reconnecting one of three replicas is not recovery when
the same malformed occurrence may arrive on every connection.

### Structural-Admission Scope

- Public ticker envelope/event/row admission, raw-value correlation typing,
  enum-backed structure diagnostics, and one unknown-count continuity cause.
- Ordered control-only delivery through the existing bounded public and stealth
  queues, with all configured source IDs resolved by the existing bridge.
- Aggregate ticker-envelope liveness qualification, detached component health,
  worker-survival/ordering/recovery tests, living documentation, graph evidence,
  and one task-ending commit.

### Structural-Admission Non-Goals

- No worker-wide exception suppression, reconnect/retry, private-feed,
  numeric-admission, crossed-quote, stale-event, product-routing, configuration,
  strategy-definition, reveal-decision, or trigger-state change.
- No database/schema/data, transaction, persistence interface, order/fill
  identity, operator wire/UI/CLI, deployment, bootstrap, reset, candle-backfill,
  production-database, exchange-activity, or Git-push change.
- No exact missing-event count, product guess, repair of malformed rows, or
  claim that a foreign product is safe evidence for a configured source.

### Structural-Admission Acceptance Criteria

1. Every JSON structural shape is handled before the sole ticker worker;
   malformed values cannot terminate it, poison latest state, or reach effects.
2. Raw occurrence correlation suppresses redundant malformed replica copies,
   while same-source repeats retain established occurrence semantics.
3. Valid configured siblings retain order and continue after rejected siblings;
   a typed all-product boundary is published first with no fabricated count.
4. All-invalid evidence uses one control-only queue item, and public/stealth
   overflow recovery preserves its boundary alongside exact local loss.
5. Structurally unusable ticker evidence cannot arm or advance aggregate
   liveness; heartbeat and structurally valid empty-list behavior is unchanged.
6. Unexpected downstream exceptions still escape the ticker worker and cannot
   be relabeled as structure recovery.
7. Fixed fault counters and first-occurrence warnings are detached and bounded.
8. The complete local non-external gate, changed-Python compilation,
   `git diff --check`, living docs, graph build/check, agent state, and one
   single-line task commit are reconciled.

Implementation evidence: raw-value correlator, structural admission, mixed and
control-only event, liveness, overflow-recovery, bridge-reason, worker-survival,
and loud-downstream-failure tests cover the accepted contract. The complete
local non-external gate passes 2,066 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation and `git diff --check` pass. The
373-file/8,929-symbol/1,671-test/209-semantic-record repository-graph
build/check passes without parse findings, fatal errors, history-snapshot
errors, or check mismatches.

## Separately Approved Crossed-Quote Admission Amendment

The 2026-11-30 focused review found that independently finite bid and ask
fields could still form an impossible crossed pair. `best_bid > best_ask`
produced a negative spread that satisfied the maximum-spread reveal condition,
bypassed the anchor spread ceiling, supplied plausible-looking quote-derived
prices, entered operator and telemetry projections, and could be persisted in
lifecycle audit evidence.

The approved contract treats quote coherence as pair-level field evidence:

- A positive finite pair is usable only when `best_bid <= best_ask`. Equality
  is a valid locked quote with zero spread.
- A crossed pair makes both fields unavailable through the established `0.0`
  sentinel. The system cannot prove which side is wrong and must not swap,
  clamp, preserve, or guess either value.
- Product identity, price, volume, raw correlation identity, ticker ordering,
  aggregate liveness, and fixed-time evidence remain usable. There is no whole-
  ticker rejection, reconnect, or continuity boundary.
- Spread truth becomes unknown and resets only an in-progress spread hold.
  Quote-dependent reveal and anchor pricing retain their already approved
  configured-limit and last-trade fallback semantics.
- One domain helper owns positive finite quote coherence and derived-spread
  semantics. Public admission remains authoritative; the bridge and evaluator
  retain narrow compatibility defenses, and audit derivation cannot persist a
  negative or false zero spread for an unavailable pair.
- `PublicTickerQuoteFault` owns the fixed diagnostic vocabulary. Process-local
  health counts every crossed row and warning emission remains bounded to the
  first occurrence of each category.

### Crossed-Quote Scope

- Pair-level public quote admission after queue selection and before the first
  per-ticker side effect.
- Shared domain coherence, bridge/evaluator compatibility, derived lifecycle
  spread safety, process-local diagnostics, tests, living documentation,
  repository-graph evidence, and one task-ending commit.

### Crossed-Quote Non-Goals

- No full ticker rejection, bid/ask repair, last-known-good quote substitution,
  price-versus-book relation, quote-size validation, missing-event claim,
  reconnect, retry, or feed-continuity cause.
- No operator protocol/UI freshness feature, database schema/data migration,
  product routing, order/fill identity, deployment, bootstrap, reset, external
  exchange activity, cross-venue aggregator change, or Git push.

### Crossed-Quote Acceptance Criteria

1. A crossed positive finite pair becomes `0.0`/`0.0` before strategy or any
   later effect; valid price and volume siblings continue in order.
2. A locked quote remains usable and produces an exact zero spread.
3. Crossed evidence cannot satisfy or continue a spread hold and cannot become
   a TOP_OF_BOOK or MIDPOINT reference.
4. Operator spread projection omits the pair, telemetry writes nullable quote
   values, and lifecycle audit derives no negative or false zero spread.
5. Raw correlation, queue recovery, aggregate liveness, price/time conditions,
   and established reveal/anchor fallback semantics remain unchanged.
6. Fixed enum-backed counters count every occurrence, warn once, and do not
   fabricate a market-continuity boundary.
7. The complete local non-external gate, changed-Python compilation,
   `git diff --check`, living docs, graph build/check, agent state, and one
   single-line task commit are reconciled.

Implementation evidence: the authoritative public component sanitizes the
pair before its first ordered side effect and exposes enum-backed count-all,
warn-once health. The bridge and spread evaluator defend direct compatibility
calls; operator projection, telemetry, lifecycle/reveal audit derivation, and
database snapshot fallback share the coherent-spread rule. Regression and unit
coverage prove crossed-pair sanitization, valid price/volume continuation,
locked zero spreads, hold reset, nullable telemetry, projection omission, and
the absence of a fabricated continuity boundary. The complete local
non-external gate passes 2,080 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation and `git diff --check` pass. The
373-file/8,946-symbol/1,680-test/210-semantic-record repository-graph
build/check passes without parse findings, fatal errors, history-snapshot
errors, or check mismatches.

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

### Stage 6.3A: passive replica observation

Each required public worker has a stable numeric replica ID for its lifetime.
Every SDK `on_open` callback, including an SDK-owned reconnect, advances that
replica's generation and resets only its per-generation sequence and heartbeat
baselines. Lifetime anomaly and message counters remain attached to the stable
replica.

The component observes the parsed top-level envelope before its established
channel filters, payload deduplication, or queue admission. The fixed-size,
thread-safe tracker records:

- phase, generation, open count, message count, and configured-channel counts;
- last message, heartbeat, sequence, and heartbeat-counter evidence;
- invalid envelopes and counters, stale-generation callbacks, duplicates,
  regressions, gaps, and the number of apparently missing values; and
- detached age/staleness projections using local monotonic time.

Unknown channels increment one bounded aggregate counter and never create
dynamic per-channel state. Observation and logging are fail-soft: a tracker or
logging defect cannot reject a ticker, request reconnect, publish a continuity
reset, or mutate strategy state. At the Stage 6.3A checkpoint, the existing SDK
retry owner, ticker admission, long-window payload deduplication, queue
recovery, readiness, and shutdown contracts were unchanged; Stage 6.3B later
replaced that deduplication behavior under separate approval.

Coinbase's published material is not consistent about the scope of
`sequence_num`. Consequently, every observed sequence or heartbeat anomaly is
diagnostic evidence only. A single replica gap is not evidence that all
redundant market evidence was lost.

### Stage 6.3B: connection-aware short-window deduplication

Retain the original three-connection normalized-payload design while replacing
the payload-only 120-180 second bucket lifetime. The first
`(replica_id, generation)` source for a channel/event hash opens and wins one
occurrence cohort. A different connection generation can join that cohort once
and is suppressed as a redundant copy. When the same source has already
participated in every live cohort for that payload, its repeat opens a new
cohort and is admitted as new market evidence.

The correlation window is 250 ms from the first claim and is never refreshed
by later copies. State is lock-protected and capped at 10,000 live cohorts.
Claim-time expiry replaces the former background rotation worker. Missing
source metadata, invalid time, serialization failure, and unexpected
correlation defects fail open. Capacity evicts the oldest cohort, preferring
possible duplicate delivery over uncertain market-evidence loss.

Coinbase exposes no cross-connection ticker event ID, and its sequence is
connection-local. This remains an explicit heuristic, not exactly-once
delivery. One event seen only by a source absent from an earlier identical live
cohort is inherently ambiguous. The short window bounds that risk; Stage 6.3B
does not infer loss, reset strategy continuity, or change reconnect policy.

### Stage 6.3C: aggregate blind-interval boundary

The canonical public configuration observes heartbeat and ticker envelopes
from every replica through one monotonic union-liveness clock. The tracker arms
on the first usable configured-channel envelope and emits one recovered blind
interval only when the next usable envelope arrives more than three seconds
after the previous union evidence. Startup before arming does not create a
boundary. Per-replica sequence and heartbeat-counter anomalies remain passive
Stage 6.3A diagnostics and never create a boundary.

Recovery creates one all-product `MarketContinuityBoundary`. Its aggregate
interval count and longest observed duration are truthful, but its missing
event count is unknown. Exact per-product counts exist only for events the
local public or stealth FIFO actually discards. A continuity-observer defect
also creates an unknown-count fail-closed boundary; it cannot silently let a
continuous hold survive an untrusted observer.

The public ticker-ingress lock atomically merges a pending boundary into the
next admitted ticker and preserves it through newest-envelope queue recovery.
The ticker worker publishes that boundary once before any ticker in the
retained envelope. The bridge resolves all products in one call, and the
stealth FIFO carries or merges the immutable boundary through its own bounded
recovery. Consumption resets only in-progress continuous price/spread
conditions under the existing per-order locks. Time-delay definitions and
already `TRIGGERED` snapshots are unchanged. A reset persistence failure keeps
the existing peer-reset-then-latch-and-pause fail-closed behavior.

This is continuity safety, not loss reconstruction. Heartbeats continuing
while server-side ticker events are omitted, gaps of three seconds or less,
and silence that has not yet recovered remain undetectable by this boundary.
No sequence or heartbeat counter is converted into a market-event count.

## Stage 6.3C Scope

- One shared `MarketContinuityCause` enum and immutable, mergeable boundary
  that distinguishes exact local queue loss from unknown-count feed evidence.
- One fixed-size aggregate public-feed tracker using the existing shared
  three-second health threshold and local monotonic time.
- Atomic pending-boundary handoff through the public ticker queue, strategy
  port, bridge product resolution, and stealth FIFO recovery.
- Ordered continuous price/spread hold reset before the first admitted
  recovery ticker reaches condition evaluation.
- Detached continuity health, truthful diagnostics, focused unit/regression
  coverage, living documentation, graph evidence, and one task-ending commit.

## Stage 6.3C Non-Goals

- No missing-event inference from Coinbase sequence or heartbeat counters and
  no exact-loss claim for an aggregate blind interval.
- No reconnect/retry, primary/failover selection, startup-readiness, public
  deduplication, strategy-definition, reveal-decision, or trigger-state change.
- No database/schema, persistence, order identity, operator wire/UI/CLI,
  deployment, bootstrap, reset, candle-backfill, production-database,
  exchange-activity, or Git-push change.
- No claim that continuous market evidence is observable before recovery or
  while heartbeat envelopes continue normally.

## Stage 6.3C Acceptance Criteria

1. The tracker arms without a startup reset, is thread-safe and bounded, and
   emits one interval across concurrent recovery callbacks only after a union
   evidence gap greater than three seconds.
2. Per-replica sequence and heartbeat-counter observations remain passive and
   never supply a missing market-event count or reconnect decision.
3. Exact local FIFO loss and unknown-count aggregate blindness remain distinct
   typed evidence when boundaries merge through repeated recovery.
4. One pending boundary survives public and stealth queue overflow and is
   consumed before the retained ticker reaches stealth condition evaluation.
5. Only in-progress continuous price/spread holds reset; time-delay and
   `TRIGGERED` state remain unchanged, and persistence failure still latches
   and pauses fail closed.
6. Existing public retry, startup, shutdown, side-effect ordering, schema,
   persistence, deployment, reset, and candle-backfill behavior is unchanged.
7. The complete local non-external gate, changed-Python compilation,
   `git diff --check`, executable module boundary, and graph build/check pass.
8. Code, tests, living docs, design spec, graph evidence, agent state, and one
   single-line task commit are reconciled.

## Stage 6.3A Scope

- Stable public worker replica IDs and per-open generations.
- Passive envelope-sequence and heartbeat-counter observation before filtering.
- Fixed-size, lock-protected replica health and detached snapshots.
- Structured generation and anomaly logs.
- Focused unit/regression coverage, living documentation, boundary declaration,
  repository graph, and task-ending commit.

## Stage 6.3A Non-Goals

- No ticker acceptance, payload identity, deduplication, queue recovery,
  continuity-reset, reconnect, readiness, shutdown, or strategy-policy change.
- No schema, persistence, operator wire/UI/CLI, deployment, bootstrap, reset,
  candle-backfill, process-boundary, production database, or exchange activity.
- No claim that one public replica's counter discontinuity proves aggregate
  market-data loss.

## Stage 6.3A Acceptance Criteria

1. Every configured public worker binds one stable replica ID, and each SDK
   open advances an isolated generation and resets its counter baselines.
2. Parsed envelopes are observed before existing filtering and admission while
   invalid JSON remains visible as an invalid-envelope observation.
3. Replica/channel state is fixed-size, thread-safe, detached on read, and uses
   local monotonic time for age/staleness.
4. Sequence/heartbeat anomalies and tracker failures cannot change ticker
   admission, deduplication, queue recovery, reconnect, or strategy behavior.
5. Existing SDK retry, startup readiness, shutdown, operator wire, schema,
   persistence, deployment, reset, and candle-backfill behavior is unchanged.
6. The complete local non-external gate, changed-Python compilation,
   `git diff --check`, module-boundary freeze, and repository-graph build/check
   pass.
7. Implementation, tests, living documentation, graph evidence, and one-line
   task commit are reconciled.

## Stage 6.3B Scope

- One market-data-owned channel-plus-event payload correlator using stable
  replica/generation source identity.
- A non-refreshing 250 ms monotonic window, 10,000-cohort hard cap, oldest
  capacity eviction, and fail-open uncertainty policy.
- Removal of the long-window component `EventProcessor` ownership, its two
  bucket constructor controls, and its background rotation worker.
- Detached correlation health counters, focused unit/race/regression coverage,
  living documentation, boundary declaration, repository graph, and
  task-ending commit.

## Stage 6.3B Non-Goals

- No aggregate blind-interval, missing-count, continuity-reset, reconnect, or
  strategy authority; those remain Stage 6.3C decisions.
- No exact cross-connection event-identity claim and no primary/failover socket
  selection.
- No ticker queue recovery, side-effect ordering, readiness, SDK retry,
  shutdown ordering, schema, persistence, order identity, operator wire/UI/CLI,
  deployment, bootstrap, reset, candle-backfill, production database, or
  exchange activity change.
- No removal or semantic rewrite of compatibility-only `EventProcessor` or
  `EventBridge`.

## Stage 6.3B Acceptance Criteria

1. Near-simultaneous identical payloads from three connection generations
   admit one occurrence, while same-source repeats admit a new occurrence.
2. Channel remains part of normalized identity; top-level timestamp and
   sequence remain excluded; replica/generation is cohort evidence only.
3. Correlation is atomic, monotonic, bounded, claim-expiring, detached on read,
   and fail-open whenever source or correlation evidence is uncertain.
4. The bucket rotation worker and its component configuration are absent; all
   required public workers still launch before readiness.
5. Existing public health observation, SDK retry, ticker queue recovery,
   side-effect order, aggregate continuity authority, operator wire, schema,
   persistence, deployment, reset, and candle-backfill behavior is unchanged.
6. The complete local non-external gate, changed-Python compilation,
   `git diff --check`, module-boundary freeze, and repository-graph build/check
   pass.
7. Implementation, tests, living documentation, graph evidence, and one-line
   task commit are reconciled.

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
- Merely shortening the old payload buckets: still suppresses a legitimate
  same-connection repeat inside the shorter window and retains imprecise
  rotation lifetime.
- Adding timestamp or sequence to the hash: timestamps differ across redundant
  sockets and sequences are connection-local, so fan-out copies no longer
  correlate.
- Adding replica identity to the hash: makes every redundant copy unique and
  defeats the three-connection design.
- Selecting one primary public socket: adds failover and aggregate-continuity
  policy that belonged to the then-separately gated Stage 6.3C; the implemented
  stage instead preserves all configured replicas.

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
- No removal of `EventBridge`; it remained a compatibility wrapper while the
  canonical component owned `EventProcessor` directly at the Stage 6.2
  checkpoint. Stage 6.3B later replaced only that canonical dependency.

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
intentional runtime observability/lifecycle differences. At that closeout,
Stage 6.3 remained unapproved and independently gated.

## Stage 6.3A Closeout

All seven Stage 6.3A acceptance criteria are satisfied. Each configured public
worker owns a stable replica ID, SDK opens advance isolated generations, and a
fixed-size lock-protected tracker observes decoded envelope sequences,
heartbeat counters, anomalies, and monotonic staleness before the established
filter/deduplication/admission path. Tracker failures and observed gaps remain
fail-soft diagnostics with no strategy or recovery authority.

The complete local non-external gate passed 1,896 tests with 17 skipped and 11
external tests deselected. Changed-Python compilation and `git diff --check`
passed. Repository-graph build/check reported 437 files, 8,947 symbols, 1,552
indexed tests, and 203 semantic records with no parse findings, fatal errors,
or mismatches. The executable boundary remains three reverse imports, zero
runtime import cycles, 19 broad constructor capabilities, and five reflection
signatures; the new helper is in the existing market-data zone and item 6 stays
empty.

No ticker admission, deduplication, queue recovery, continuity reset, reconnect
ownership, startup readiness, strategy, schema, persistence, operator wire/UI,
deployment, bootstrap, reset, candle backfill, production database, or exchange
behavior changed. At that checkpoint, Stages 6.3B and 6.3C remained unapproved
and separately gated.

## Stage 6.3B Closeout

All seven Stage 6.3B acceptance criteria are satisfied. Three redundant public
connections remain in place, but normalized channel/event payloads now enter
atomic, non-refreshing 250 ms occurrence cohorts keyed by source replica and
generation. Same-source repeats remain admissible; ambiguous identity,
serialization, clock, and capacity cases fail open. State is capped at 10,000
live cohorts, and the former minute-scale buckets and rotation worker are gone.

The complete local non-external gate passed 1,908 tests with 17 skipped and 11
external tests deselected. Changed-Python compilation and `git diff --check`
passed. Repository-graph build/check reported 439 files, 8,974 symbols, 1,561
indexed tests, and 203 semantic records with no parse findings, fatal errors,
history-snapshot errors, or mismatches. The executable boundary remains three
reverse imports, zero runtime import cycles, 19 broad constructor capabilities,
and five reflection signatures; the new helper is in the existing market-data
zone and item 6 stays empty.

No aggregate continuity authority, reconnect or retry policy, ticker recovery,
side-effect order, strategy policy, schema, persistence, operator wire/UI/CLI,
deployment, bootstrap, reset, candle backfill, production database, or exchange
activity changed. At that checkpoint, Stage 6.3C remained unapproved and
separately gated.

## Stage 6.3C Closeout

All eight Stage 6.3C acceptance criteria are satisfied. One fixed-size
aggregate tracker now detects a recovered union-liveness gap greater than three
seconds across configured public heartbeat/ticker envelopes. It emits one
typed all-product boundary with an unknown missing-event count. Exact positive
counts remain limited to locally discarded public or stealth FIFO events, and
the immutable model rejects contradictory cause/evidence combinations.

The public ingress lock preserves pending evidence through newest-envelope
recovery; the ticker worker publishes it before the retained snapshot; and the
bridge plus scheduler retain it through their bounded FIFO. Consumption resets
only in-progress continuous price/spread holds under existing per-order locks.
Time-delay definitions, `TRIGGERED` state, reconnect ownership, readiness,
deduplication, and ticker side-effect order are unchanged.

The mandatory regression gate passed 1,136 tests with 17 skipped. The complete
local non-external gate passed 1,924 tests with 17 skipped and 11 external tests
deselected. Changed-Python compilation and `git diff --check` passed. Repository
graph build/check reports 442 files, 9,016 symbols, 1,574 indexed tests, and 204
semantic records with no parse findings, fatal errors, history-snapshot errors,
or mismatches. The executable boundary remains three reverse imports, zero
runtime import cycles, 19 broad constructor capabilities, and five reflection
signatures; the market-data observer and shared domain value add no debt.

No database/schema, persistence, order identity, reconnect/retry, startup,
operator wire/UI/CLI, deployment, bootstrap, reset, candle backfill, production
database, exchange activity, or Git-push behavior changed.

## Fresh-Database Warm-Load Amendment

`market_tick` remains optional lazy telemetry outside the canonical 15-table
deployment schema. On a fresh database, `PublicMarketDataComponent.start()`
starts the recorder and then the metrics warm-load worker. Recorder retention
also begins asynchronously, so the history SELECT could previously win the
race against retention's first lazy table preparation and log
`UndefinedTable`. The later retention sweep or first tick created the table,
but that process's one-shot metrics hydration had already returned zero.

The concrete adapter now enters its existing `_storage_lock`-guarded lazy
preparation before every history read, matching insert and retention behavior.
Preparation still uses its independent short-lived connection; the SELECT
still uses a separate independent history connection; live writes and
retention still use the shared serialized runtime client. Concurrent first
read and retention attempts therefore perform one preparation and the read
cannot reach PostgreSQL before it completes.

Preparation failure remains best effort: `_storage_ready` is not published,
the warm loader reports zero through its existing exception boundary, and a
later insert or retention sweep may retry. This amendment adds no required
table, bootstrap/reset/setup step, synchronous startup dependency, metrics
retry loop, trading effect, or Coinbase activity. Regression coverage proves
an actual absent-table first read and a blocked concurrent retention/read
interleaving.

## Resolved Implementation Decision

During implementation, a realistic replay regression proved that naive stored
UTC datetimes were interpreted in the host timezone and could appear newer than
live evidence. The operator approved treating those database values explicitly
as UTC. Aware timestamps retain their supplied timezone.

## Implementation Mapping

- Composition: `main.py::build_application_runtime`
- Product topology and split subscriptions: `configuration.py`
- Exact execution-product admission: `core/execution_core.py::ExecutionCore`
- Public owner: `business/public_market_data.py::PublicMarketDataComponent`
- Passive replica health:
  `business/public_feed_health.py::PublicFeedHealthTracker`
- Aggregate feed continuity:
  `business/market_continuity.py::AggregatePublicFeedContinuityTracker`
- Shared typed continuity evidence:
  `core/market_continuity.py::MarketContinuityBoundary`
- Short-window redundant-event correlation:
  `business/public_event_correlator.py::CrossReplicaEventCorrelator`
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
- Operator ticker/source contract: `operator_api/schema.json`
- Source-aware lifecycle audit: `genai_tools/audit_order_lifecycle.py`
- Source-scoped optional candle archive: `genai_tools/backfill_candles.py`
- Regression coverage: `tests/regression/test_market_metrics_tracker.py`,
  `tests/regression/test_market_tick_recorder.py`,
  `tests/regression/test_public_market_data_component.py`,
  `tests/unit/test_market_continuity.py`,
  `tests/unit/test_public_feed_health.py`,
  `tests/unit/test_public_event_correlator.py`,
  `tests/unit/test_order_engine_ticker_ingress.py`,
  `tests/regression/test_redundant_public_ticker_fanout.py`,
  `tests/regression/test_execution_core_contract.py`, and
  `tests/regression/test_user_channel_patch_dispatch.py`
