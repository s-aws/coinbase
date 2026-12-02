# Design Spec: Post-Modularization Performance Baseline and Optimization

| Field | Value |
|---|---|
| Status | `ACCEPTED` |
| Operator approval | Stage 10.1 plan, Stage 10.2A no-database harness, and Stage 10.2B isolated-database harness explicitly approved on 2026-12-02 |
| Checklist or objective | Post-modular-monolith Stage 10 |
| Last evidence review | 2026-12-02 Stage 10.2B baseline from `prod` at `3285e3d1` plus the task worktree |
| Implementation | Stages 10.2A and 10.2B complete; evidence-review stop active before Stage 10.3 |

> This accepted design records the objective that follows the completed
> modular-monolith boundary checklist. Separate approval activated and
> completed the Stage 10.2A no-database and Stage 10.2B isolated-test-database
> harness boundaries. Runtime instrumentation, optimization, production-
> database mutation, live exchange work, and process extraction remain
> unauthorized.

## Problem

The modular-monolith checklist established explicit ownership, narrow
interfaces, bounded queues, backpressure, durable handoffs, exact
reconciliation, and one canonical command path. Those changes make performance
faults attributable and optimization safer, but they do not prove that the
runtime is fast.

The completed boundary checklist has no comparable before/after latency
distribution, throughput baseline, resource budget, or end-to-end performance
SLO. Treating Stage 9.4 architecture closeout as completion of the original
consistency-and-speed objective would therefore stop after the prerequisite
refactor and leave its performance claim unmeasured.

Stage 10 must preserve correctness as a hard constraint. A faster result that
weakens per-`client_order_id` ordering, idempotency, durable state, continuity
evidence, backpressure, or fail-closed recovery is a regression rather than an
optimization.

## Evidence From the Current Checkout

- [`agent_state.md`](../agent_state.md) records modular-monolith checklist items
  1 through 9 as complete. Stage 9.4 deliberately retained one process and
  required a measured trigger before any deployment-unit extraction.
- [`scripts/stress_cancel_burst.py`](../../scripts/stress_cancel_burst.py),
  [`scripts/stress_cancel_pipeline.py`](../../scripts/stress_cancel_pipeline.py),
  and [`scripts/stress_user_recovery.py`](../../scripts/stress_user_recovery.py)
  already provide exchange-free whole-workload wall time, CPU, memory, thread,
  file-descriptor, and bounded-state evidence for cancellation and private-feed
  recovery paths. They are useful foundations, not component-level latency
  baselines.
- [`scripts/performance_reporting.py`](../../scripts/performance_reporting.py),
  [`scripts/performance_baseline.py`](../../scripts/performance_baseline.py),
  and [`scripts/run_performance_baseline.sh`](../../scripts/run_performance_baseline.sh)
  now implement the Stage 10.2A bounded report contract and the four approved
  no-database, no-exchange workloads. Their regression contract is
  [`tests/regression/test_performance_baseline.py`](../../tests/regression/test_performance_baseline.py).
- [`scripts/performance_database_baseline.py`](../../scripts/performance_database_baseline.py)
  and [`scripts/run_performance_database_baseline.sh`](../../scripts/run_performance_database_baseline.sh)
  now extend that same report contract through the canonical shared cursor,
  lifecycle dispatcher, private cancellation pipeline, and restart/recovery
  fixture. Their regression contract is
  [`tests/regression/test_performance_database_baseline.py`](../../tests/regression/test_performance_database_baseline.py).
- [`business/public_market_data.py::PublicMarketDataComponent._process_ticker_event`](../../business/public_market_data.py)
  retains the ingress monotonic timestamp, then holds `ticker_lock` across
  strategy publication, projection, telemetry submission, metrics, volume
  signals, and due anchor repricing. The current health snapshot reports queue
  depth and fault counts but no queue-wait or stage-service distribution.
- [`core/user_feed_processor.py::UserFeedProcessor.snapshot_metrics`](../../core/user_feed_processor.py)
  reports queue depth, pending work, active keys, generation state, and
  desynchronization counts. It does not report keyed-dispatch queue wait,
  reducer service time, or end-to-end execution convergence percentiles.
- [`database/database.py::PostgresDB.get_cursor`](../../database/database.py)
  correctly serializes each complete cursor/commit/rollback transaction on one
  re-entrant lock. It does not measure lock wait or transaction hold time, so
  shared-database contention is currently an inference rather than a measured
  bottleneck.
- [`business/stealth_lifecycle_delivery.py::StealthLifecycleDispatcher.snapshot_health`](../../business/stealth_lifecycle_delivery.py)
  exposes durable backlog counts, the oldest undelivered timestamp, worker
  liveness, and last success/error. It does not expose claim, service, or
  end-to-end delivery latency distributions.
- [`external/coinbase_client.py::_ReadOnlyRateLimitGate`](../../external/coinbase_client.py)
  serializes read admission and shares cooldown/quota state to protect Coinbase
  limits. It does not expose admission wait, service time, queued callers, or
  throttled-time distributions.
- Repository-graph `task:testing` routes performance work to the existing
  stress infrastructure. The current `conc:ticker_critical_section` record is
  `conflicted` because slow downstream anchor work can extend the ticker
  critical section; this is a candidate for measurement, not proof of the
  highest-cost bottleneck.

## Accepted Decision

Continue with one modular-monolith process while establishing a reproducible,
exchange-free performance baseline and bounded component-level attribution.
Use those measurements to rank bottlenecks, then review and optimize one
coherent bottleneck at a time. Re-run the identical workload after every
optimization and reject changes that improve speed by weakening consistency or
recovery contracts.

The baseline should distinguish at least:

1. ingress-to-queue wait from queue service time;
2. same-`client_order_id` serialization from independent-order concurrency;
3. lock wait from critical-section hold time;
4. database admission wait from transaction duration;
5. lifecycle creation age from claim and delivery duration;
6. REST read admission/cooldown wait from transport service time;
7. operator publication/fanout cost from authoritative mutation cost; and
8. steady-state throughput from restart/recovery time and resource growth.

SLO values will be proposed only after the baseline is reproducible. Choosing
targets first would manufacture precision without knowing the current workload
distribution or host variance.

### Recommended first implementation boundary

The first baseline should be harness-owned rather than production-owned.
Existing constructor injection and component interfaces allow timed fake sinks,
fake transports, controlled worker functions, and deterministic clocks to
attribute work without adding counters or locks to the runtime. This is the
smallest boundary that can disprove or prioritize candidate bottlenecks while
introducing no steady-state production overhead.

Use one versioned `performance-baseline/v1` JSON report contract. Every report
must identify the Git commit, dirty-state flag, Python/platform/CPU metadata,
workload name and parameters, warm-up count, measured repetitions, sample
count, correctness assertions, and resource measurements. Latency summaries
use milliseconds plus deterministic nearest-rank p50/p95/p99 and explicit
minimum/maximum values. The initial baseline has no host-sensitive speed
pass/fail threshold; correctness, settling, bounded queues, and leak/resource
guards remain hard failures.

The initial no-database substage should cover:

- public ticker direct and queued processing with timed strategy, projection,
  recorder, metrics, volume, and anchor sinks, including bounded-queue recovery;
- `KeyedSerialDispatcher` same-key FIFO versus independent-key concurrency,
  separating submission-to-start wait from callable service time;
- `_ReadOnlyRateLimitGate` concurrent admission, missing-budget spacing,
  advertised exhaustion, and 429 recovery with fake SDK calls only; and
- the existing operator cancellation-publication harness under the same report
  metadata/summary contract.

The isolated-test-database substage should then cover shared cursor wait/hold
behavior, lifecycle backlog claim/delivery, private event-to-durable
quiescence, and restart recovery. It must retain the existing port-5432 refusal
and delete only workload-owned UUID rows.

## Ownership and Invariants

- Existing component owners retain every state mutation and lock. Measurement
  must observe boundaries without creating another execution path.
- Internal work remains partitioned and correlated by `client_order_id`;
  exchange `order_id` remains exchange-facing only.
- Measurement state must be bounded, finite, detached, and free of unbounded
  per-order or per-product label cardinality.
- Instrumentation failure must not mutate trading state, suppress required
  recovery, or fabricate continuity. Whether a specific metric fails open or
  makes a benchmark invalid must be declared before implementation.
- Deterministic exchange-free harnesses may use the isolated test database and
  fake transports only after their stage receives explicit implementation and
  diagnostic-mutation approval. Production credentials, the production
  database, live Coinbase capacity, Resume, placement, and cancellation are
  outside the baseline.
- Existing bounded queues, overload behavior, retry/quarantine paths,
  transaction ownership, and startup-paused deployment remain unchanged until
  a separately approved optimization stage says otherwise.

## Public Contract

Stage 10 does not initially add or change an operator RPC, notification,
browser view, CLI, environment variable, production schema, or deployment
unit.

The first accepted measurement contract is a versioned, harness-owned JSON
report with workload metadata, sample counts, p50/p95/p99/max latencies,
throughput, CPU, RSS, queue high-water marks, and correctness assertions.
Whether a bounded subset later belongs in production health or operator health
is deferred and requires a separate runtime and protocol/UI review.

## Failure and Transaction Semantics

- Benchmark setup and teardown must use the existing isolated test-database
  contract and leave no production or exchange side effect.
- A report is invalid if the workload did not settle, queues did not drain,
  expected durable rows differ, recovery did not converge, or measurement
  samples were dropped without explicit accounting.
- Timing collection must not widen existing locks or database transactions.
- Warm-up, repetitions, host/runtime metadata, workload size, and percentile
  calculation must be explicit so a later comparison uses the same contract.
- Performance thresholds cannot replace correctness assertions or the complete
  regression gate.

## Scope

- Inventory existing timing, queue, lock, database, lifecycle, REST-admission,
  resource, and recovery evidence.
- Define one reusable measurement vocabulary and bounded report format.
- Extend or reuse exchange-free harnesses for public ticker bursts, same-key
  and independent-key private dispatch, database contention, lifecycle backlog
  delivery, REST admission/cooldown, operator fanout, and restart recovery.
- Capture a reproducible baseline and rank bottlenecks by measured impact.
- Propose one separately approved optimization stage at a time and compare it
  against the unchanged baseline workload.
- Reassess process boundaries only if a Stage 9.4 trigger is measured and the
  smaller in-process remedy is insufficient.

## Non-Goals

- No speculative optimization before baseline evidence.
- No microservice or additional deployment unit merely because interfaces now
  exist.
- No weakening of ordering, idempotency, durability, continuity, backpressure,
  retry, quarantine, or fail-closed recovery.
- No production database benchmark, live Coinbase load test, exchange order,
  cancellation, Resume, reset, or manual row repair.
- No operator-console performance page, new RPC, or persistent telemetry table
  in the initial measurement stage.
- No bundled lifecycle-outbox purge or permanent event-ID deduplication; those
  remain independently deferred maintenance decisions.

## Alternatives Rejected

1. **Optimize the ticker lock immediately.** It is a credible candidate, but
   current evidence cannot show whether ticker work, database serialization,
   REST admission, lifecycle delivery, or another path dominates observed
   latency.
2. **Treat existing whole-run stress limits as the baseline.** They protect
   bounded resource behavior but cannot attribute time to a queue, lock,
   transaction, transport gate, or downstream consumer.
3. **Split components into services now.** Stage 9.4 found no measured trigger;
   a split would add replay, supervision, health, deployment, and multi-process
   locking obligations before proving a scaling benefit.
4. **Measure only in production.** Live observations are useful later, but they
   are not reproducible and would entangle venue variability, real credentials,
   and trading risk with the first baseline.

## Staged Plan and Blast Radius

### Stage 10.0 - Codification and focused investigation

- Record that modular-monolith completion is the prerequisite for, not the
  completion of, the consistency-and-speed objective.
- Inventory current observability and stress coverage without source or runtime
  mutation.
- Produce the Stage 10.1 measurement plan and unresolved decisions.

### Stage 10.1 - Measurement contract and harness design

- Specify workload fixtures, warm-up, repetitions, clocks, sample bounds,
  percentile calculation, correctness assertions, and report schema.
- Decide the smallest safe instrumentation points and quantify acceptable
  measurement overhead.
- Review affected constructors, interfaces, locks, database paths, tests,
  documentation, and graph records.
- Stop for explicit implementation approval.

### Stage 10.2A - No-database attributable baseline

- Add a reusable harness-only report/percentile utility and deterministic
  public-ticker, keyed-dispatch, fake-REST-admission, and operator-publication
  workloads.
- Touch no runtime owner, production schema, operator contract, configuration,
  or deployment path.
- Proposed implementation surface: new performance runner/reporting code under
  `scripts/`, its Bash launcher, complete regression coverage for report
  validation and workload correctness, testing documentation, agent state,
  and repository-graph routing/evidence.
- Run the complete local gate, graph reconciliation, and approved no-database
  workloads. Stop and review the evidence before widening measurement.

Completed on 2026-12-02 within the approved harness-only surface. The default
smoke profile passed before the default baseline ran five repetitions. The
`performance-baseline/v1` report recorded zero violations and all four
workloads passed their ordering, concurrency, recovery, bounded-state,
quiescence, and no-I/O assertions. Fixture setup and warm-up occur before the
wall/CPU/throughput window; teardown occurs after that window and before net
resource-growth accounting. Aggregate per-repetition wall-time p50/p95 was
3.313/3.610 ms for public ticker, 269.148/270.066 ms for keyed dispatch,
32.036/32.101 ms for fake REST admission, and 73.845/76.352 ms for operator
publication on the recorded Python 3.14.8/Linux host. Maximum thread and
file-descriptor growth were zero. These measurements are a reproducible
snapshot for later review, not speed thresholds, SLOs, bottleneck conclusions,
or optimization approval.

### Stage 10.2B - Isolated-database and recovery baseline

- After separate approval for isolated test-database mutation, add controlled
  shared-cursor contention, lifecycle backlog/delivery, private
  event-to-durable quiescence, and restart/recovery workloads.
- Reuse the existing test-database launcher, production-port refusal,
  workload-owned UUID cleanup, and exchange-free client guards.
- Extend rather than fork the existing cancellation-pipeline and user-recovery
  behavior paths.
- Continue to make no production instrumentation, schema, protocol, or
  deployment change.

Completed on 2026-12-02 within the separately approved isolated-test-database
surface. The smoke profile passed before the default baseline ran five
repetitions. The `performance-baseline/v1` report recorded zero violations;
all generated lifecycle projections and private-event durable rows were exact,
all queues/claims/locks drained, stale generations were fenced, restart state
rehydrated, no exchange client was constructed, and every repetition removed
only its generated UUID rows. On the recorded Python 3.14.8/Linux host, shared-
cursor lock-wait p50/p95 was 3.787/8.416 ms while transaction-hold p50/p95 was
1.186/1.296 ms; lifecycle creation-to-delivery p50/p95 was 53.358/67.092 ms;
25-order private-event batches reached durable quiescence at p50/p95
102.490/108.342 ms; and restart snapshot recovery p50/p95 was
95.279/102.009 ms. Maximum net thread and file-descriptor growth were zero.
These values are an attributable host snapshot, not an SLO, bottleneck ranking,
or optimization approval. Stage 10.3 remains a separate evidence-review step.

### Stage 10.3 - Baseline report and bottleneck ranking

- Record reproducible measurements, variance, correctness evidence, and host
  metadata.
- Rank bottlenecks by end-to-end impact and identify which are confirmed,
  disproved, or still unknown.
- Propose initial SLOs and one smallest coherent optimization.

### Stage 10.4 - Evidence-driven optimization iterations

- Give every bottleneck its own reviewed plan and implementation approval.
- Compare before/after results with the identical workload and reject any
  correctness, recovery, or resource regression.

### Stage 10.5 - Performance regression gate and architecture reassessment

- Promote only stable, host-tolerant limits into recurring validation.
- Revisit a deployment-unit split only when a measured Stage 9.4 trigger cannot
  be met cleanly inside the process. A process split remains a new objective,
  not an automatic Stage 10 result.

## Acceptance Criteria

Stage 10 is complete only when:

1. representative workloads have reproducible metadata and bounded reports;
2. reports include p50/p95/p99/max latency, throughput, CPU, RSS, queue bounds,
   and workload-specific correctness/recovery assertions;
3. queue, lock, transaction, lifecycle, REST-admission, and recovery costs are
   attributable rather than inferred from whole-run wall time;
4. at least one measured bottleneck has a reviewed before/after optimization,
   or evidence shows that current performance meets the accepted SLOs without
   a code optimization;
5. all consistency, ordering, idempotency, durability, recovery, and bounded-
   resource contracts remain intact;
6. the complete local non-external suite, applicable harnesses, documentation,
   and repository graph pass; and
7. any remaining candidates and process-extraction triggers are explicitly
   deferred with evidence rather than silently dropped.

## Resolved Stage 10.1 Decisions

1. Select baseline and pressure workload sizes only after a bounded smoke
   calibration on the current host; record the selected sizes in every report.
2. Require at least five repeated baseline runs before setting a host-variance
   tolerance or proposing SLOs.

## Decisions Deferred Until Baseline Evidence

1. Which measured bottleneck, if any, justifies later production-owned bounded
   counters rather than continued harness-only observation?
2. What maximum steady-state CPU/memory overhead would be acceptable for any
   later production instrumentation?
3. Which subset, if any, should eventually be exposed through operator health
   rather than retained in benchmark reports and logs?

## Implementation Mapping

Stage 10.0 documentation and read-only investigation are complete, the Stage
10.1 measurement plan is accepted, and the separately approved Stage 10.2A
and Stage 10.2B implementations completed on 2026-12-02. Both stages changed
harness, test, documentation, and graph artifacts only; Stage 10.2B also
refactored the existing recovery stress scenario into one shared fixture and
extracted its existing private-dispatch quiescence wait so benchmark and stress
commands retain a single behavior path. Both stages produced a passing smoke
plus five-repetition baseline. Stage 10.3 measurement analysis and all
production runtime instrumentation or optimization are later, separately
approved work.
