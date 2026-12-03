# Design Spec: Post-Modularization Performance Baseline and Optimization

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Stages 10.1 through 10.4 explicitly approved on 2026-12-02; Stage 10.5A evidence promotion and Stage 10.5B deploy-only gate explicitly approved on 2026-12-03 |
| Checklist or objective | Post-modular-monolith Stage 10 |
| Last evidence review | 2026-12-03 clean deploy-only gate at `4a14e88f` |
| Implementation | Stage 10 is complete through the Stage 10.5 reference-host regression gate and architecture reassessment; one modular-monolith process is retained |

> This accepted design records the objective that follows the completed
> modular-monolith boundary checklist. Separate approval activated and
> completed the Stage 10.2A no-database and Stage 10.2B isolated-test-database
> harness boundaries plus the Stage 10.3 evidence analysis and confirmation
> gate. Separate approval also activated and completed the first Stage 10.4
> optimization and the Stage 10.5 evidence promotion, deploy-only regression
> gate, and architecture reassessment. Production instrumentation, production-
> database mutation, live exchange work, runtime deployment, and process
> extraction remain separately gated.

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

Completed on 2026-12-02 under the separately approved analysis-only boundary.
No production code, database, schema, protocol, configuration, deployment, or
operator surface changed. The no-database baseline was rerun from a clean
`a730a4da` checkout on Python 3.14.8/Linux; its report had SHA-256
`8d9fd885119f40d6368e37347d3879f589b45461e3f45fc7037bbf0ea867ac1a`,
five repetitions, four passing workloads, and zero violations. The isolated-
database report had SHA-256
`aac44767c07dc94ce42c2eb39f8ade90007f7da4813306e89725afb7fba560ac`,
five repetitions, four passing workloads, exact stdout/file equivalence, and
zero violations. Both used the same four-CPU reference host and Python
runtime. The database report was produced from the exact Stage 10.2B task
worktree later committed as `a30f4197`, but its metadata correctly records
`git_dirty=true`; it therefore has only one cross-session sample and weaker
provenance than the clean no-database rerun.

#### Reproducibility and variance

The clean no-database rerun remained close to the earlier Stage 10.2A evidence:

| Workload wall time | Earlier p95 | Clean rerun p95 | Change | Across-repetition wall CV |
|---|---:|---:|---:|---:|
| Public ticker | 3.610 ms | 3.249 ms | -10.0% | 4.22% |
| Keyed dispatch | 270.066 ms | 268.474 ms | -0.6% | 0.16% |
| REST read admission | 32.101 ms | 31.909 ms | -0.6% | 0.35% |
| Operator publication | 76.352 ms | 76.340 ms | 0.0% | 0.68% |

Across-repetition wall CV in the isolated-database report was 1.94% for shared
cursor contention, 5.42% for lifecycle backlog delivery, 1.67% for private
durable quiescence, and 0.86% for restart/recovery. Five repetitions establish
a useful reference-host snapshot, but they do not establish production-tail
behavior or a portable SLO. Lifecycle has the highest observed run variance;
public ticker has the largest cross-session drift.

#### Ranked evidence

| Priority | Surface | Evidence | Conclusion |
|---:|---|---|---|
| 1 | Private event to durable quiescence | 25-order batch p95 108.342 ms; amortized p95 4.334 ms/order; 238 items/s mean | Highest-impact canonical steady-state path measured, but the report does not split its database statements, lock admission, reducer work, and durable writes. It is optimization-relevant but not optimization-ready. |
| 2 | Shared PostgreSQL cursor admission | Lock-wait p95 8.416 ms is 86.1% of 9.770 ms end-to-end p95; transaction-hold p95 is 1.296 ms | Contention on the one serialized connection is confirmed under eight-worker pressure. The isolated synthetic transaction does not prove how much of private-path latency it causes; a connection-pool or transaction-ownership change would be too broad without that attribution. |
| 3 | Lifecycle outbox delivery | Backlog creation-to-delivery p95 67.092 ms; append-to-claim is 86.2% of that p95; delivery transaction p95 is 2.273 ms | The delivery transaction is disproved as the dominant cost in this fixture. The pre-claim number is not a production poll measurement: the fixture uses a 5 ms poll and starts the worker only after all 32 rows are appended, while production uses the one-second fallback poll. Production steady-state claim latency remains unknown. |
| 4 | Operator publication | End-to-end p95 19.375 ms; publication wait is 70.2% of p95 | Acceptable in the one-client harness. The harness is clamped to a 10 ms interval while production defaults to 250 ms, so it measures serialization/fanout cost rather than production UI freshness. Multi-client fanout remains unknown. |
| 5 | Keyed private dispatch | Same-key p95 203.122 ms and independent-key p95 51.212 ms are 99.5% and 97.9% queue wait | Expected pressure behavior, not a demonstrated defect: the fixture submits 200 simultaneous 1 ms jobs to four workers, while the runtime owns 16 workers and must preserve same-`client_order_id` FIFO. Removing same-key serialization is forbidden. |
| 6 | Restart recovery | Snapshot recovery p95 102.009 ms is only 6.8% of the 1,504.141 ms full scenario p95 | Rehydration itself is not the dominant full-scenario cost. The result supplies no process-split trigger. |
| 7 | Public ticker and REST admission | Queued ticker p95 is 1.332 ms with 0.004 ms service; rate-limited REST p95 is 3.390 ms with 0.310 ms fake service | Ticker queueing is small under zero-delay sinks. REST wait is the intended quota/cooldown protection and must not be shortened for benchmark speed, especially after observed real 429 pressure. Real sinks and Coinbase transport remain unmeasured. |

No measurement supports a deployment-unit split. Every workload preserved its
correctness contract, queues and claims drained, and maximum net thread and
file-descriptor growth remained zero. The largest numbers are either an
unattributed durable path, deliberate same-key serialization, configured rate
protection, or a fixture that is not production-equivalent. Optimizing the
largest raw p95 would therefore be speculative.

#### Provisional reference-host budgets

These are candidate benchmark ceilings for the exact versioned workloads, not
accepted production SLOs and not recurring test gates. Correctness, exact
durability, FIFO, cleanup, quiescence, zero exchange access, and zero net
thread/file-descriptor growth remain hard gates regardless of timing.

| Exact workload metric | Observed p95 | Candidate ceiling |
|---|---:|---:|
| Public ticker queued end-to-end | 1.332 ms | 2 ms |
| Keyed dispatch independent/same-key end-to-end | 51.212 / 203.122 ms | 75 / 300 ms |
| REST concurrent/rate-limited end-to-end | 2.528 / 3.390 ms | 4 ms, while never violating configured spacing/cooldown |
| Operator publication end-to-end | 19.375 ms | 25 ms |
| Shared cursor end-to-end / transaction hold | 9.770 / 1.296 ms | 15 / 2 ms |
| Lifecycle backlog creation-to-delivery | 67.092 ms | 100 ms |
| Private 25-order batch / amortized order | 108.342 / 4.334 ms | 150 / 6 ms |
| Restart snapshot / complete recovery scenario | 102.009 / 1,504.141 ms | 150 / 2,000 ms |

Promotion requires at least three clean, separate-session baseline reports on
the reference-host class, an accepted policy for host variance, and a decision
about whether the metric is a benchmark regression budget or a production
SLI. The current evidence does not justify production-owned instrumentation or
an operator-health protocol addition.

#### First optimization decision

The smallest coherent optimization is a bounded in-process wake hint from the
canonical post-commit lifecycle path to `StealthLifecycleDispatcher`, while
retaining its one-second durable polling fallback. This would avoid lowering
the poll interval and increasing idle database traffic; a lost hint would
still converge through the durable outbox. It must not run before commit,
bypass leasing/order, make delivery success part of the producer transaction,
or weaken restart recovery.

#### Production-default idle-poll confirmation

Completed on 2026-12-02 under the separately approved isolated-test-database
boundary. The existing runner now includes one
`stealth_lifecycle_idle_poll` workload. Fixture setup and warm-up remain outside
the measured event interval. The workload starts the real dispatcher without a
`poll_seconds` override, waits for one completed empty claim and health cycle,
then commits exactly one measured lifecycle event through the canonical
persistence path. It does not add a runtime wake mechanism.

The clean five-repetition report from `51ac296e` used Python 3.14.8/Linux on
the four-CPU reference host, recorded `git_dirty=false`, passed all five
database workloads with zero violations, and had SHA-256
`c9c6a54d8193a457af312d150909a73d1dc6df50a4ac232c4bd7ccf5d1c96295`.
The confirmation workload produced:

| Metric | p50 | p95 |
|---|---:|---:|
| Append transaction | 1.157 ms | 1.463 ms |
| Append to claim | 1,009.341 ms | 1,010.755 ms |
| Claim transaction | 10.913 ms | 11.881 ms |
| Delivery transaction | 1.958 ms | 2.191 ms |
| Enqueue to delivery | 1,011.309 ms | 1,012.955 ms |
| Workload wall time | 1,017.323 ms | 1,018.357 ms |

Every repetition observed exactly one empty pre-append claim, then exactly one
measured append, claim, delivery, outbox row, lifecycle-history row,
event-stream row, and snapshot with no quarantine or exchange access. Cleanup
was exact, and maximum net RSS, thread, and file-descriptor growth were zero.
Append-to-claim accounts for 99.8% of enqueue-to-delivery p95, so the default
poll wait—not projection delivery—is the confirmed dominant mechanism in this
steady-state case.

This result confirmed the wake-hint premise but not a production SLO, user-
visible impact, production event-rate distribution, or process-split trigger.
It supplied the separately reviewed Stage 10.4 acceptance target: use the exact
same workload, require p95 append-to-claim at or below 100 ms, do not increase
idle claim polling, retain durable fallback delivery when the hint is absent,
and preserve bounded stop, leasing, ordering, quarantine, and requeue behavior.

#### Stage 10.4 first optimization evidence

Completed on 2026-12-02 under the separately approved implementation boundary.
`main.py` now composes one coalescing `StealthLifecycleWakeSignal` into the
canonical execution-persistence adapter and existing dispatcher. The adapter
signals only after an outbox-producing helper has returned from its commit and
only when the helper's typed result or successful transition batch establishes
that new outbox work exists. This covers terminal-child creation, canonical
stealth-state and execution-state commits, distinct placement blocks, and
placement-attempt prepare, finalize, and accepted-recovery commits. A notifier
failure is logged and suppressed, so it cannot turn committed producer truth
into an apparent rollback. The signal owns no queue or durable truth; it merely
wakes the existing claimant. The code-owned one-second poll remains unchanged
and delivers when no hint is sent.

The clean five-repetition report from `3a570745` used Python 3.14.8/Linux on
the same four-CPU reference host, recorded `git_dirty=false`, passed all five
database workloads with zero violations, and had SHA-256
`80948ebb0459058a07e73282dc28dd134112b04bb3c09dad96ff8763aadbfd60`.
The identical already-idle workload produced:

| Metric | Stage 10.3 before p95 | Stage 10.4 after p95 | Change |
|---|---:|---:|---:|
| Append to claim | 1,010.755 ms | 1.380 ms | -99.86% (732.4x faster) |
| Delivery transaction | 2.191 ms | 1.482 ms | descriptive only; delivery was not changed |

The after report also recorded 1.232 ms append-to-claim p50, 1.380 ms maximum,
and 4.321 ms creation-to-delivery p95. Every repetition observed exactly one
empty pre-append claim, one post-commit wake hint, one measured append/claim/
delivery, exact outbox/history/event-stream/snapshot rows, no quarantine, and
zero exchange calls. All five workloads retained exact correctness and zero
p95 file-descriptor or thread growth. The acceptance target is therefore met
without a shorter poll interval or a parallel delivery path. These reference-
host results still do not establish production-tail behavior, a production
SLO, a user-visible impact estimate, or a process-split trigger.

### Stage 10.4 - Evidence-driven optimization iterations

- The first reviewed iteration, post-commit lifecycle wake-up, is complete.
- Give every additional bottleneck its own reviewed plan and implementation
  approval.
- Compare before/after results with the identical workload and reject any
  correctness, recovery, or resource regression.

### Stage 10.5 - Performance regression gate and architecture reassessment

- Promote only stable, host-tolerant limits into recurring validation.
- Revisit a deployment-unit split only when a measured Stage 9.4 trigger cannot
  be met cleanly inside the process. A process split remains a new objective,
  not an automatic Stage 10 result.

#### Stage 10.5A promotion evidence

Completed on 2026-12-03 under the separately approved evidence-only boundary.
Three clean paired sessions used the same Python 3.14.8, four-CPU x86_64 Linux
reference host, exact configurations, exact workload parameters, and five
repetitions per report. Every `performance-baseline/v1` report passed all
workload correctness assertions with zero exchange calls and zero maximum net
thread/file-descriptor growth. The six report SHA-256 values and their exact
commits/timestamps are versioned in `scripts/performance_budgets.json`; the
paired report hashes are:

| Session | No-database | Isolated database |
|---|---|---|
| 1 | `8d9fd885119f40d6368e37347d3879f589b45461e3f45fc7037bbf0ea867ac1a` | `80948ebb0459058a07e73282dc28dd134112b04bb3c09dad96ff8763aadbfd60` |
| 2 | `e234e3dc9b353cb92d5db1ce40bd3971c8e11202946d9d166f5a55a478e0ede8` | `b557ce6fe97f3a0a1c875ddc003d96c068e5f2ae4f06c042bc78acbe594f1a6c` |
| 3 | `7397c95fc303b9549bb75317a101c327ab4e5144f2fd8cde65b3bd21f5e6a845` | `ac95d4467de40a581de52d572e8c7cc70e528488a9e6c2e2bf7034de7c2119da` |

The promoted exact-workload p95 ceilings are 2 ms public queued ticker; 75/300
ms independent/same-key dispatch; 4/5 ms concurrent/rate-limited REST
admission; 25 ms operator publication; 15/2 ms shared-cursor end-to-end/hold;
100 ms lifecycle backlog delivery; 100 ms idle append-to-claim; 150/6 ms
private batch/amortized order; and 150/2,000 ms restart snapshot/full recovery.
The rate-limited REST ceiling was raised from the provisional 4 ms to 5 ms
because the clean evidence maximum was 3.406 ms; silently accepting the tighter
number would turn normal host variance into a flaky deployment gate.

#### Stage 10.5B recurring gate

The separately approved implementation adds one versioned budget/evidence
manifest, one data-driven evaluator, and one shell owner around the existing
baseline launchers. `scripts/run_performance_gate.sh` requires a clean current
commit, forces the isolated loopback database at port `9876`, removes Coinbase
credentials and runtime-database settings from its children, runs each baseline
once, and evaluates exact host, configuration, workload, correctness, exchange,
resource, and timing contracts without automatic retry. Only one latest report
pair and evaluation are retained under ignored
`.local/performance-evidence/gate/`.

The recurring owner is stopped-runtime deployment preflight. The gate is not
part of ordinary pytest or `scripts/validate_release.sh`; foreground deployment
runs it after clean release validation and before production-database bootstrap
or `python -m main`. A host mismatch fails rather than silently widening a
budget. These ceilings remain exact reference-host benchmark budgets, not
production SLIs, operator-health telemetry, or a portable service SLO.

The architecture reassessment still supports one modular-monolith process.
The only attributable bottleneck selected for optimization was solved with the
smaller in-process post-commit wake hint, and all promoted workloads remain
inside their ceilings. There is no measured Stage 9.4 trigger that justifies
the replay, supervision, availability, security, and deployment complexity of
a process split.

The one authorized clean gate attempt at
`4a14e88f7bb1c30cbc2b703c2b3b61f4c3e1f121` passed all 14 timing contracts
with zero violations. Its no-database, isolated-database, and evaluation
SHA-256 values are
`e70cbdee8b9817db808fbf837cfaf8998595d61593497b7818bd2dea8c1d0cc4`,
`d47d52ca51678c3e5574d7af46b6e9e1aedacb6a0fe10fc7e21a9bbf476afcce`,
and `97cafee39e46631aea22c85e53e91b5401f2b06f3477b12518e28a81bfd18efc`.
Both baseline reports proved the exact clean commit and host/configuration/
workload contracts, all correctness assertions, zero exchange calls, and zero
maximum net thread/file-descriptor growth. The complete local suite then
passed 2,242 tests with 11 intentionally deselected. No deployment or restart
was performed.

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

## Decisions After Baseline Evidence

1. No measured surface yet justifies production-owned bounded counters;
   performance evidence remains harness-owned.
2. A production instrumentation overhead budget remains deferred because no
   production instrumentation is proposed.
3. No performance metric is ready for operator health. Production UI
   freshness, multi-client fanout, real Coinbase transport, lifecycle event
   rates, and user-visible impact remain unknown. The reference-host lifecycle
   polling mechanism is attributable and its first in-process remedy is
   verified, but that is not a production SLI.

## Implementation Mapping

Stage 10.0 documentation and read-only investigation are complete, the Stage
10.1 measurement plan is accepted, and the separately approved Stage 10.2A
and Stage 10.2B implementations completed on 2026-12-02. Both stages changed
harness, test, documentation, and graph artifacts only; Stage 10.2B also
refactored the existing recovery stress scenario into one shared fixture and
extracted its existing private-dispatch quiescence wait so benchmark and stress
commands retain a single behavior path. Both stages produced a passing smoke
plus five-repetition baseline. The separately approved Stage 10.3 analysis
completed on 2026-12-02 and found no optimization-ready bottleneck or process-
split trigger. The later, separately approved confirmation harness added the
production-default idle-poll case to the same database runner and confirmed the
poll wait as one attributable, reviewable optimization candidate. The first
separately approved Stage 10.4 iteration then composed a best-effort post-commit
wake hint into the existing producer and dispatcher path and reduced the exact
idle append-to-claim p95 from 1,010.755 ms to 1.380 ms without changing the
durable poll or correctness contracts. Stage 10.5A then established three
clean, paired, exact-contract evidence sessions, and the separately approved
Stage 10.5B implementation promoted those results into one deploy-only
reference-host gate over the unchanged baseline runners. Additional
optimization, production instrumentation, production SLOs, live exchange
work, and process extraction remain separately reviewed work.
