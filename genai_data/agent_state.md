# Agent State

## Status

- Workflow stage: `COMPLETE` for the approved operator-reviewed execution-
  quarantine recovery workflow.
- Completed objective: distinguish durable execution quarantine from transient
  private-feed reconnects and provide one narrow, replay-safe operator workflow
  for a price-only Coinbase edit that leaves an internally owned limit order
  terminally `FILLED` and settled.
- Implementation approval: on 2026-12-16 the operator explicitly approved the
  revised recovery implementation after fresh Coinbase evidence proved that
  `client_order_id` `7068f1e8-f010-5350-9b80-75e903aea6e0` had filled after its
  accidental external price edit, invalidating the previously approved cancel
  action. Approval includes source, tests, living documentation, repository-
  graph reconciliation, and one task-specific commit.
- Approved behavior boundary: the console will surface the exact blocking
  execution quarantine; a read-only review will freeze fresh bracketed Get
  Order, accepted edit-history, complete fill, local-state, and consequence
  evidence; confirmation will re-read and require the same digest before one
  atomic audited venue-revision transition queues the existing exact two-pass
  reconciler with originating automation disabled. Existing canonical fill,
  logical execution, and durable terminal-follow-up semantics remain the only
  effect path, and the runtime must remain non-admitting and paused.
- Existing-data and safety boundary: only an internally owned, managed,
  price-only revision with unchanged identity/product/side/size, matching
  accepted edit history, exact terminal `FILLED`/settled evidence, and the
  expected untouched quarantine may advance. Evidence drift, open/unsettled
  orders, size or identity changes, prior effects, missing ownership, or any
  conflict remains quarantined. Internal identity remains `client_order_id`;
  Coinbase `order_id` remains exchange-facing evidence only.
- Explicit non-goals: no generic unquarantine/reset, raw database repair,
  customer/tenant framework, open-order adoption, size/side/product/identity
  revision, automatic resume, production database mutation, live recovery
  execution, Coinbase mutation, deployment/restart, Git push, or unrelated
  cancellation/clear-all change.
- Operational boundary: implementation approval does not authorize applying
  recovery to the live row. Deployment and the exact live resolution require
  separately reviewed operator authority after the implementation passes all
  gates.
- Implemented result: runtime/bootstrap projections expose bounded durable
  execution-recovery health; the console labels the condition `Private ·
  Blocked`, displays the exact `client_order_id` and reason, and disables
  Resume. PAUSED-only review and digest-bound confirmation re-prove complete
  Coinbase order/edit/fill evidence, atomically append a tagged venue-revision
  audit, and queue the existing exact reconciler with automation disabled.
  Canonical fill convergence and terminal effects remain the only completion
  path.
- Validation evidence: the complete non-external Python gate passes 2,276
  tests with 11 external tests deselected. Deterministic protocol checking,
  lint, strict TypeScript checking, all 126 operator-console tests, production
  build, and two-asset verification pass with manifest
  `c6818ed2f92e23bf2663c09605898a6f259d2a8e2f47692b14a34a29247df521`.
  `git diff --check` passes. Repository-graph rebuild and check pass with 447
  files, 12,966 symbols, 1,808 indexed tests, 224 semantic records, and zero
  parse, fatal, history-snapshot, or mismatch findings.
- Operational result: no production database content, Coinbase API/order,
  trading admission, running process, deployment, restart, or Git push was
  changed. The named live quarantine remains untouched and still requires a
  separately approved deployment and operator-reviewed resolution.

- Workflow stage: `COMPLETE` for the approved Clear All stale-cancellation
  settlement correction.
- Completed objective: reviewed Clear All can delete terminal stealth rows
  whose only apparent exposure is stale aggregate revealed quantity, but only
  when every accepted placement has matching, converged, applied, zero-fill
  authoritative `CANCELLED` evidence from at least two stable passes.
- Implementation approval: on 2026-12-09 the operator explicitly approved the
  previously proposed scoped repair after production investigation found 38
  blocked logical rows backed by 47 matching accepted placements. Every
  placement had zero fills, matching exchange identity, `CANCELLED` REST truth,
  `CONVERGED` reconciliation, `APPLIED` effects, and at least two stable passes.
- Implemented boundary: terminal rows without pending intent or active placement
  identifiers are deferred to the durable deletion guard instead of being
  re-cancelled; the database guard may account stale revealed quantity only
  from complete per-placement terminal proof. Nonterminal state, pending
  intent, active identities, fills, missing/mismatched evidence, incomplete
  convergence/effect delivery, and undelivered lifecycle rows remain global
  deletion blockers. The execution-state table is locked before canonical
  stealth and lifecycle evidence so the proof cannot change during deletion.
- Validation evidence: the complete non-external Python gate passes 2,264
  tests with 11 external tests deselected. `git diff --check` passes.
  Repository-graph rebuild and check pass with 446 files, 12,742 symbols,
  1,798 indexed tests, 223 semantic records, and zero parse, fatal,
  history-snapshot, or mismatch findings.
- Explicit non-goals: no production database mutation or backfill, no Coinbase
  call, no schema change, no weakening of per-order CANCEL PENDING projection,
  no UI/protocol change, no runtime restart/deployment, and no Git push.
- Operational boundary: the current production rows remain untouched until a
  separately authorized deployment and a newly reviewed operator Clear All.
  Any row without the complete narrow zero-fill cancellation proof must continue
  to fail closed and retain all canonical state. No production database,
  Coinbase API, trading, runtime process, deployment, restart, or Git push was
  changed.

- Workflow stage: `COMPLETE` for the approved private-feed phase wire-contract
  correction.
- Completed objective: restore successful `v1.session.bootstrap` by aligning
  the operator schema and sole browser consumer with the canonical lowercase
  `UserFeedPhase.value` strings already emitted by the engine.
- Implementation approval: on 2026-12-09 the operator explicitly approved the
  exact recommended repair: correct the protocol schema and console handling,
  regenerate TypeScript declarations, add producer-aligned regression coverage,
  reconcile living documentation and repository-graph evidence, run the complete
  local validation gate, and create one task-specific commit.
- Root cause: WebSocket-resilience commit `eef5fc8d` introduced uppercase-only
  schema and frontend fixtures while `UserFeedProcessor.snapshot_metrics()`
  continued to publish the established lowercase enum values. Handcrafted
  protocol fixtures masked the real-producer mismatch, so bootstrap result
  validation fails before a browser session can activate.
- Implemented boundary: `operator_api/schema.json` now declares the four
  lowercase enum values, generated TypeScript bindings and the private-feed
  view model consume those same values, and the operator-protocol regression
  ties the schema vocabulary and representative bootstrap payload directly to
  `UserFeedPhase.value`. The API reference records the exact wire strings.
- Validation evidence: deterministic protocol generation, lint, TypeScript
  checking, 122 frontend tests, production build, and asset verification pass.
  The complete non-external Python gate passes 2,256 tests with 11 external
  tests deselected. `git diff --check` passes. Repository-graph rebuild and
  check pass with 446 files, 12,737 symbols, 1,796 indexed tests, 223 semantic
  records, and zero parse, fatal, history-snapshot, or mismatch findings.
- Explicit non-goals: no change to `UserFeedPhase`, user-feed processing,
  admission, reconciliation, database/schema, trading, Coinbase activity,
  listener ports, Tailscale, runtime deployment/restart, or Git push.
- Operational boundary: no database content, Coinbase API, trading, listener,
  Tailscale, running process, deployment, restart, or Git push was changed. The
  currently running process remains safely paused and requires separately
  authorized redeployment/restart to load the repair.

- Workflow stage: `COMPLETE` for the approved WebSocket resilience design.
- Completed objective: keep automation safe and recoverable across public and
  private Coinbase WebSocket interruptions without letting feed recovery erase
  an operator pause.
- Implementation approval: on 2026-12-06 the operator explicitly approved the
  complete recommended repository stage, rather than the smaller pause-only
  correction: indefinitely self-healing public replicas, aggregate-public-feed
  blindness gating, a private-feed-owned admission interlock, bootstrap plus
  exact reconciliation before private-feed recovery, bounded escalation to a
  sticky pause, and distinct Browser/Public/Private console health.
- Approved ownership boundary: `RuntimeController` owns typed admission
  interlocks; `OrderEngine` owns private-feed recovery and reconciliation;
  `PublicMarketDataComponent` owns replica recovery and aggregate continuity;
  `StealthOrderBridge` owns the narrow suppression of work that requires fresh
  public market data. Existing order reconciliation and operator projection
  paths remain the only implementations.
- Safety invariants: cancels, fills, and persistence continue during an
  interlock; private-feed non-LIVE blocks all new originations; aggregate public
  blindness blocks only market-dependent reveal/reprice work; clearing a
  feed-owned interlock never changes manual `PAUSED` state; recovery is proven
  by fresh evidence and exact convergence rather than by a connected socket
  alone.
- Operational boundary: external process supervision and off-host alert
  delivery are the accepted next deployment stage, but require an explicit
  host supervisor and notification-destination contract. This repository stage
  does not invent either external owner or mutate the running deployment.
- Implemented boundary: public replica owners recover for the process lifetime
  with fresh clients and capped shutdown-aware backoff; aggregate blindness
  gates only work requiring public evidence; private non-LIVE phases own a
  typed origination interlock until snapshot durability and exact authoritative
  reconciliation prove recovery; the console reports Browser, Public, and
  Private health independently.
- Validation evidence: focused backend contracts passed, then the complete
  non-external repository gate passed 2,256 tests with 11 explicitly deselected
  external tests. Deterministic protocol generation, lint, TypeScript checking,
  122 operator-console tests, production build, asset verification, Python
  compilation, and `git diff --check` pass. Repository graph rebuild and check
  pass with 446 files, 12,737 symbols, 1,796 indexed tests, 223 semantic
  records, and zero parse, fatal, history-snapshot, or mismatch findings.
- Operational boundary: no Coinbase call, production database mutation,
  runtime restart, deployment, alert delivery, or Git push was performed.

- Workflow stage: `COMPLETE` for the approved anchor-reprice no-op safety
  correction.
- Completed objective: prevent an anchor price that quantizes to the active
  venue price from canceling and rearming a revealed order at the identical
  price.
- Implementation approval: after reviewing exact durable state for
  `client_order_id` `8e3e082a-0ee7-4045-9f91-f42002b05282`, the operator
  approved the minimal backend guard, one revealed-order regression, complete
  validation, graph/state reconciliation, task commit, and post-commit runtime
  restart on 2026-12-06.
- Root cause: slide mode deliberately clears the minimum-change and hysteresis
  gates. When a configured quote-unit step was smaller than the product price
  increment, nearest-tick normalization returned the current price and the
  strict less-than gate treated zero movement as actionable.
- Implemented boundary: `_should_skip_anchor_reprice` now rejects exact zero
  price delta before any cancellation/rearm request. Policy values, tick
  normalization, nonzero threshold equality, and operator-console behavior are
  unchanged; the engine does not silently enlarge a configured slide step.
- Regression evidence: a revealed slide-mode no-op returns false, creates no
  `pending_rearm`, performs no persistence write, and sends no Coinbase cancel.
- Validation evidence: Python compilation and `git diff --check` pass. The
  complete non-external suite passes 2,249 tests with 11 opt-in external tests
  deselected. Repository graph rebuild passes with 445 files, 12,603 symbols,
  1,789 indexed tests, 223 semantic records, and zero parse, fatal, history, or
  evidence findings.
- Operational boundary: the correction does not alter the existing order or
  its mistaken `$0.01` GOL slide step. The approved supported runtime restart
  follows the clean task commit; no order, database, Coinbase API, or Git push
  mutation is part of this change.

- Workflow stage: `COMPLETE` for the approved compact per-order anchor
  repricing observability correction.
- Completed objective: keep the selected strategy view glanceable while exposing
  whether anchor repricing is scheduled, rearming, blocked, unscheduled, or
  disabled plus its latest current-state evidence.
- Implementation approval: the operator explicitly approved the compact
  progressive-disclosure recommendation, existing-state-only implementation,
  regression coverage, complete validation, graph/state reconciliation, and
  task-ending commit on 2026-12-06. Historical price transitions are explicitly
  deferred.
- Implemented boundary: one bounded anchor-activity view model derives current
  status, schedule, recent successful count, logical/venue limits, reference,
  decision, profitability block, and rearm evidence from the existing
  projection. A compact status card and native collapsed detail disclosure
  render that state, and one latest-success entry joins the existing bounded
  evidence list.
- Accuracy boundary: successful anchor evidence comes from `reprice_history`,
  because `last_reprice_at` is also used by manual moves. Exact terminal-cancel
  intents are not labeled rearming or scheduled, and a stale profitability
  reason cannot override a newer successful decision.
- Interaction contract: the disclosure node is mounted once and remains
  attached and open across equivalent live projection renders; only its
  noninteractive values are refreshed.
- Validation evidence: deterministic protocol generation, lint, TypeScript
  checking, 120 frontend tests, production build, and asset verification pass.
  The complete non-external Python gate passes 2,248 tests with 11 opt-in
  external tests deselected. Repository graph evidence was reviewed and
  rebuilt with 445 files, 12,602 symbols, 1,788 indexed tests, and zero parse,
  fatal, history, or mismatch findings.
- Operational boundary: no runtime, production database, Coinbase API,
  deployment, restart, or Git push was touched.
- Explicit non-goals: no historical old-price/new-price ledger, chart, new tab,
  modal, raw JSON, protocol/schema/backend/database/order-lifecycle behavior,
  deployment, runtime restart, or Git-push change.

- Workflow stage: `COMPLETE` for the approved strategy-navigation action
  stability correction.
- Completed objective: preserve an unchanged strategy-row DOM node across
  unrelated live console renders so hover and click events remain reliable.
- Evidence: every console render calls `#renderStrategyList`, which currently
  empties and recreates every row even when the separately rebuilt navigation
  model is semantically unchanged. The detached row loses a pointer sequence
  and restarts its hover styling.
- Implementation approval: the operator explicitly approved the two-file
  frontend correction, regression coverage, complete validation, graph/state
  reconciliation, and task-ending commit on 2026-12-06.
- Approved boundary: compare the complete ordered navigation-item fields and
  skip only an unchanged list rebuild; legitimate identity, order, status,
  selection, label, hierarchy, activity, or orphan-state changes still render.
- Implemented change: one complete navigation-item equality guard in
  `operator_console/src/view.ts` plus one DOM regression in
  `operator_console/tests/view.test.ts`; no other production behavior changed.
- Validation evidence: deterministic protocol generation, lint, TypeScript
  checking, 117 frontend tests, production build, and asset verification pass.
  The complete non-external Python gate passed 2,248 tests with 11 opt-in
  external tests deselected. Repository graph rebuild and check pass with 445
  files, 12,599 symbols, 1,788 indexed tests, 223 semantic records, and zero
  parse, fatal, history, or mismatch findings.
- Operational boundary: no live runtime, production database, Coinbase API,
  deployment, restart, or Git push was touched.
- Explicit non-goals: no CSS, other view subtree, global-store, WebSocket,
  protocol, backend, database, order-lifecycle, deployment, runtime restart,
  or Git-push change.

- Workflow stage: `COMPLETE` for the approved operator-composer action
  stability correction.
- Completed objective: keep reviewed Submit and Edit controls attached while
  unrelated live WebSocket projections update the global console store.
- Evidence: every observed WebSocket message updates the global store;
  `renderConsole` then calls the composer view with the unchanged controller
  state, and the view recreates the complete review subtree. A replacement
  between pointer-down and pointer-up prevents the browser click event and
  repeatedly restarts the hover transform.
- Implementation approval: the operator explicitly approved the two-file
  frontend correction, regression coverage, complete validation, graph/state
  reconciliation, and task-ending commit on 2026-12-06.
- Approved boundary: the composer view will ignore an exact same-state render,
  and its DOM regression will prove reviewed action nodes survive that render
  and remain actionable.
- Implemented change: one render-identity guard plus one focused DOM regression;
  no production file outside the composer view changed.
- Validation evidence: deterministic protocol generation, lint, TypeScript
  checking, 116 frontend tests, production build, and asset verification pass.
  The complete non-external Python gate passed 2,248 tests with 11 opt-in
  external tests deselected. Repository graph rebuild and check pass with 445
  files, 12,598 symbols, 1,788 indexed tests, 223 semantic records, and zero
  parse, fatal, history, or mismatch findings.
- Operational boundary: no live runtime, production database, Coinbase API,
  deployment, restart, or Git push was touched.
- Explicit non-goals: no CSS, global-store, WebSocket, protocol, backend,
  database, order-lifecycle, deployment, runtime restart, or Git-push change.

- Workflow stage: `COMPLETE` for the approved runtime-bootstrap test
  environment isolation correction.
- Completed objective: runtime-bootstrap subprocess regressions are independent
  of an operator's ambient `DEPLOYMENT_DATABASE_MODE` while preserving explicit
  coverage of both `fresh` and `existing` modes.
- Evidence: with `DEPLOYMENT_DATABASE_MODE=existing` exported by the operator,
  three fresh-schema tests copied that value through `os.environ.copy()` and
  correctly caused the production bootstrap to reject their empty isolated
  schemas. Production mode selection behaved as designed; the tests did not
  own their mode input.
- Implementation approval: the operator explicitly approved the narrow test
  hardening plan, complete validation under ambient `existing`, graph/state
  reconciliation, and task-ending commit on 2026-12-06.
- Approved boundary: the existing fresh-schema fixture will set exact `fresh`,
  so its subprocesses cannot inherit an operator's ambient mode; tests that
  exercise invalid or existing modes retain their explicit overrides. The
  complete suite will run with ambient exact `existing`.
- Implemented change: one fixture environment assignment; production source,
  scripts, and documentation are unchanged.
- Validation evidence: Python compilation and `git diff --check` pass. The
  complete suite passed under ambient `DEPLOYMENT_DATABASE_MODE=existing` with
  2,248 tests passed and 11 opt-in external tests deselected.
- Explicit non-goals: no production bootstrap/schema/deployment behavior,
  runtime database, Coinbase, runtime process, Tailscale, operator UI/API,
  product catalog, performance budget, Git push, or deployment change.

- Workflow stage: `COMPLETE` for the explicitly approved populated-runtime
  database deployment mode.
- Completed objective: the canonical foreground launcher can restart against
  an explicitly selected, populated canonical runtime database without
  weakening the existing fresh-database guard or deleting durable state.
- Implementation approval: after deployment commit `39827ebc` passed release,
  frontend, and performance validation but failed the read-only fresh-state
  check on 20 legitimate production rows, the operator explicitly approved
  the existing-database mode, regression coverage, living-documentation and
  graph reconciliation, complete local validation, and task commit on
  2026-12-06.
- Approved contract: `DEPLOYMENT_DATABASE_MODE` defaults to `fresh`; only the
  exact explicit value `existing` selects populated-state deployment. Both
  modes retain exact configured database/user identity checks and the known
  public-table allowlist. Existing mode requires every canonical runtime table
  plus nonempty trading state, snapshots every required-table row count, runs
  the single canonical additive schema bootstrap, verifies the complete schema,
  and fails closed if any required-table row count changes. Fresh mode retains
  its zero-row requirement before and after bootstrap.
- Implemented boundary: `database.schema` now owns one shared deployment-table
  inspection path plus explicit fresh/existing verifiers. The guarded bootstrap
  validates the exact mode before connecting, performs the selected precheck,
  calls the single additive schema initializer, verifies all 15 canonical
  tables, and repeats the state check; existing mode compares the complete
  before/after count map. Regression coverage exercises invalid mode, fresh
  rejection, populated-state preservation, incomplete existing schema, and
  empty existing schema. Living deployment/schema references are reconciled.
- Validation evidence: shell and Python syntax, both script help paths, and
  `git diff --check` pass. The complete local non-external gate passed 2,248
  tests with 11 opt-in external tests deselected. Repository graph rebuild and
  check pass with 445 files, 12,598 symbols, 1,788 indexed tests, 223 semantic
  records, zero parse/fatal/history errors, and zero mismatches.
- Operational boundary: validation used only the isolated test database on
  `127.0.0.1:9876`. No production database, Coinbase API, runtime process,
  deployment, Resume, push, or Tailscale state was touched. A populated
  deployment still requires an explicit later invocation with
  `DEPLOYMENT_DATABASE_MODE=existing`; default mode remains `fresh`.
- Explicit non-goals: no destructive reset, row deletion, production-database
  execution during implementation/validation, schema redesign, trading,
  Coinbase access, runtime Resume, automatic deployment/restart, Tailscale,
  operator protocol/UI, performance-budget, product-catalog, or Git-push
  change.

- Workflow stage: `COMPLETE` for the explicitly approved deployment-lock
  inheritance correction.
- Completed objective: one nonblocking deployment launcher lock covers the
  complete foreground deployment while validation tools, the isolated test
  PostgreSQL daemon, and the canonical runtime never inherit the lock file
  descriptor.
- Implementation approval: after a failed deployment proved that the managed
  test PostgreSQL process retained FD 9 and blocked every later launcher, the
  operator explicitly approved the launcher correction, behavioral regression,
  living-documentation and graph reconciliation, complete local validation,
  task commit, and stopping the isolated test database on 2026-12-06.
- Implemented contract: the same per-user lock file is now owned by one
  external `flock --close` supervisor around a re-executed deployment. A
  mismatched internal marker fails closed, a concurrent launcher retains the
  existing immediate conflict diagnostic, child exit status propagates, and
  deployment descendants receive no lock descriptor. The behavioral
  regression holds the first launcher open, proves a second is rejected,
  daemonizes a preflight child, exits the first launcher, and proves a later
  launcher proceeds while that child remains alive.
- Operational recovery: the operator-approved stop affected only the managed
  loopback test PostgreSQL cluster on port 9876 and released the inherited
  lock. Complete validation later restarted that isolated cluster normally;
  it holds no deployment lock. No production database or runtime was touched.
- Completion evidence: shell syntax, Python compilation, and `git diff
  --check` pass; `./scripts/run_tests.sh` passes 2,244 tests with 11 external
  tests intentionally deselected; and the repository graph rebuild/check
  records 445 files, 12,583 symbols, 1,784 indexed tests, and 223 semantic
  records with zero mismatches, parse findings, fatal errors, or history-
  snapshot errors.
- Explicit non-goals: no production-database, schema, trading, Coinbase,
  operator protocol/UI, access-policy, Tailscale, performance-budget,
  runtime-state, automatic deployment/restart, Git-push, or product-catalog
  change.

- Workflow stage: `COMPLETE` for the explicitly approved deterministic
  `products.json` persistence correction.
- Completed objective: tracked product metadata serialization is independent
  of the caller's mapping insertion order while preserving the canonical
  derivatives-then-spot execution order followed by distinct public sources.
- Implementation approval: after a runtime refresh produced a semantic no-op
  key-order diff that blocked the clean release gate, the operator approved the
  focused code, regression, documentation, graph, validation, and task-commit
  scope on 2026-12-06.
- Implemented contract: one shared catalog-order helper owns runtime and
  persistence ordering; persistence iterates that canonical catalog rather
  than `products.items()`; regression coverage requires byte-identical files
  from opposite input insertion orders; living configuration documentation is
  reconciled.
- Explicit non-goals: no product selection, routing, metadata-value, Coinbase,
  database, schema, operator protocol/UI, release-cleanliness, deployment,
  runtime restart, exchange, or Git-push change.
- Completion evidence: 27 focused configuration/size regressions pass;
  `./scripts/run_tests.sh` passes 2,243 tests with 11 external tests
  intentionally deselected; `git diff --check` passes; and the repository
  graph rebuild/check records 445 files, 12,579 symbols, 1,783 indexed tests,
  and 223 semantic records with no parse findings, fatal errors, history-
  snapshot errors, or mismatches.
- Baseline and operational state: implementation began from clean `prod` at
  `0b96a9d0`; `products.json` remains unchanged by this task, and no runtime
  deployment or restart was performed.

- Workflow stage: `COMPLETE` for the explicitly approved Stage 10.5B
  reference-host performance regression gate and the post-modularization
  performance project.
- Implementation approval: after three clean, configuration-identical paired
  evidence sessions passed the reviewed Stage 10.5A budgets, the operator
  explicitly approved Stage 10.5B on 2026-12-03. The approved boundary covered
  one versioned budget/evidence manifest, one evaluator, one shell owner over
  the two existing baseline runners, stopped-runtime deployment composition,
  regression coverage, living documentation, graph reconciliation, complete
  local validation, and task commits.
- Implementation: `scripts/run_performance_gate.sh` requires a clean current
  commit, forces the loopback test database at port 9876, removes Coinbase and
  runtime-database settings from its child environment, executes each existing
  baseline exactly once, and passes both reports to the single data-driven
  evaluator. The evaluator fails closed on reference-host, commit,
  configuration, workload, correctness, exchange-call, thread/file-descriptor,
  or fixed-p95 drift. It retains only fixed ignored latest evidence. The
  foreground deployment script owns the gate after release validation and
  before runtime-database bootstrap; ordinary pytest and
  `scripts/validate_release.sh` remain free of timing gates.
- Evidence: the one authorized clean gate attempt at
  `4a14e88f7bb1c30cbc2b703c2b3b61f4c3e1f121` passed all 14 timing contracts
  with zero violations. The no-database, isolated-database, and evaluation
  SHA-256 values are respectively
  `e70cbdee8b9817db808fbf837cfaf8998595d61593497b7818bd2dea8c1d0cc4`,
  `d47d52ca51678c3e5574d7af46b6e9e1aedacb6a0fe10fc7e21a9bbf476afcce`,
  and `97cafee39e46631aea22c85e53e91b5401f2b06f3477b12518e28a81bfd18efc`.
  Both reports prove the exact clean commit, exact host/configuration/workloads,
  all correctness assertions, zero exchange calls, and zero maximum net
  thread/file-descriptor growth.
- Closeout validation: `./scripts/run_tests.sh` passed 2,242 tests with 11
  intentionally deselected; shell, Python, JSON, diff, and staged-inventory
  checks passed; and the clean-product repository graph was rebuilt and
  checked with zero mismatches or findings. No runtime deployment or restart
  was performed.
- Architecture result: the only attributable optimization candidate was fixed
  with the smaller in-process post-commit lifecycle wake hint, and every
  promoted workload remains inside its reference-host ceiling. No Stage 9.4
  process-split trigger exists, so the supported architecture remains one
  modular-monolith process.
- Explicit non-goals: no production instrumentation, production-database
  mutation, Coinbase access, runtime deployment/restart, schema, JSON-RPC/UI,
  trading behavior, polling interval, process extraction, adaptive budget,
  automatic retry, `products.json`, Git-push, or unrelated optimization
  change.

- Workflow stage: `COMPLETE` for the explicitly approved first Stage 10.4
  lifecycle wake-hint iteration. Stage 10.5 is not activated.
- Completed objective: the canonical persistence adapter now notifies the
  existing dispatcher after an outbox-producing helper returns from commit,
  while the unchanged one-second durable poll remains the recovery fallback.
- Implementation approval: immediately after the Stage 10.3 confirmation
  closeout, the operator explicitly approved Stage 10.4 on 2026-12-02. The
  approved boundary includes one bounded coalescing in-process signal shared
  by the canonical persistence adapter and existing dispatcher; post-return
  notifications for every runtime adapter operation that actually commits a
  lifecycle outbox row; existing-dispatcher composition; the identical
  `stealth_lifecycle_idle_poll` before/after workload; focused unit/regression
  coverage; isolated-test-database smoke plus five-repetition evidence;
  documentation/graph reconciliation; complete validation; and task commits.
- Implementation: `main.py` composes one `StealthLifecycleWakeSignal` into the
  canonical execution-persistence adapter and dispatcher. All seven runtime
  adapter operations that can create lifecycle outbox work notify after their
  existing helper returns and only when the typed result or successful
  transition batch establishes new work. Notification failures are logged and
  suppressed. The signal is coalescing, owns no queue, and changes neither the
  one-second fallback nor claim, leasing, ordering, retry, quarantine, exact-
  requeue, restart, or bounded-stop semantics.
- Evidence: the one-repetition smoke passed at 1.327 ms append-to-claim p95.
  The clean five-repetition baseline at `3a570745` passed all five workloads
  with zero violations and report SHA-256
  `80948ebb0459058a07e73282dc28dd134112b04bb3c09dad96ff8763aadbfd60`.
  The identical already-idle workload reduced append-to-claim p95 from
  1,010.755 ms to 1.380 ms (99.86%; 732.4x), retained the 1.0-second poll,
  observed exactly one empty pre-append claim and one post-commit hint in every
  repetition, made zero exchange calls, preserved exact projections and no
  quarantine, and recorded zero p95 file-descriptor or thread growth. The
  complete local suite passed 2,228 tests with 11 external tests deselected.
- Explicit non-goals: no schema, SQL, protocol, UI, configuration, polling-
  interval, exchange, production-database, deployment, process-boundary,
  production-SLO, recurring-gate, `products.json`, Git-push, or unrelated
  optimization change. Runtime deployment/restart is not authorized by this
  isolated implementation and evidence boundary.
- Acceptance result: the required append-to-claim p95 ceiling was 100 ms; the
  measured 1.380 ms result passes it without more frequent polling, and every
  correctness, cleanup, offline, fallback, bounded-stop, and resource gate
  passes. This is reference-host evidence, not a production SLO.

- Workflow stage: `COMPLETE` for the separately approved Stage 10.3
  production-equivalent lifecycle confirmation gate. The task stops after
  isolated-database evidence review and does not activate Stage 10.4.
- Active objective: extend the existing isolated-database baseline with one
  deterministic workload that starts the real lifecycle dispatcher with its
  production default one-second poll, proves an empty claim/health cycle has
  completed, commits exactly one measured lifecycle event after startup, and
  records append-to-claim and append-to-delivery timing through the canonical
  persistence and delivery paths.
- Implementation approval: after the Stage 10.3 analysis stop, the operator
  explicitly approved this confirmation harness on 2026-12-02. The approved
  boundary includes the existing performance runner, its regression contract,
  controlled loopback test-database mutation, workload-owned UUID cleanup,
  smoke plus five-repetition evidence, documentation/graph reconciliation,
  complete validation, commit, and another evidence-review stop.
- Safety boundary: dispatcher startup, its initial empty cycle, fixture setup,
  and warm-up stay outside the measured event interval; the constructor must
  use the production default poll rather than a new harness interval; the
  report must prove exact append/claim/delivery and projections, no quarantine,
  bounded stop, zero exchange calls, and exact cleanup. Production port 5432
  remains refused.
- Explicit non-goals: no production database, Coinbase access, Resume, order
  mutation outside workload-owned test UUIDs, runtime lifecycle wake signal,
  production code/schema/protocol/UI/configuration/deployment change, accepted
  production SLO, recurring timing gate, optimization, process extraction,
  runtime restart, `products.json` edit/stage, Git push, or Stage 10.4 work.
- Interim evidence: the new `stealth_lifecycle_idle_poll` workload extends the
  single database-baseline runner and regression contract without touching the
  runtime dispatcher. Its smoke report passed with zero violations, one empty
  pre-append claim, exact append/claim/delivery and projection counts, no
  quarantine, no exchange access, and zero net thread/file-descriptor growth.
  Append-to-claim was 1,009.854 ms while the delivery transaction was 1.835 ms,
  confirming that the production-default idle wait rather than delivery work
  dominates this case. `./scripts/run_tests.sh` then passed 2,223 tests with 11
  intentionally deselected in 20.50 seconds, and the validated harness was
  committed as `51ac296e`.
- Clean baseline evidence: five repetitions from a detached clean
  `51ac296e` checkout passed all five database workloads with zero violations
  and report SHA-256
  `c9c6a54d8193a457af312d150909a73d1dc6df50a4ac232c4bd7ccf5d1c96295`.
  Idle-poll append-to-claim p50/p95 was 1,009.341/1,010.755 ms, while delivery-
  transaction p50/p95 was 1.958/2.191 ms; append-to-claim was 99.8% of
  enqueue-to-delivery p95. Every repetition proved one empty pre-append claim,
  one exact measured append/claim/delivery and projection set, no quarantine,
  no exchange access, exact cleanup, and zero net RSS/thread/file-descriptor
  growth. This confirms the mechanism and makes the wake hint reviewable, but
  does not approve it or establish a production SLO.
- Closeout validation: the smoke and clean five-repetition database reports
  passed; the final `./scripts/run_tests.sh` passed 2,223 tests with 11
  intentionally deselected in 20.57 seconds; diff and JSONL checks passed; and
  the isolated clean-product repository graph passed with 441 files, 12,413
  symbols, 1,772 indexed tests, 223 semantic records, zero mismatches, and zero
  findings. The evidence-review stop is active before any Stage 10.4 plan or
  implementation.

- Workflow stage: `COMPLETE` for the explicitly approved Stage 10.3
  baseline analysis, bottleneck ranking, and provisional benchmark-budget
  proposal. The stage stops before any confirmation-harness implementation or
  runtime optimization.
- Active objective: determine what the Stage 10.2A/10.2B evidence actually
  proves, distinguish designed queueing and fixture artifacts from actionable
  latency, and propose the smallest evidence-driven next boundary without
  weakening consistency.
- Analysis approval: after the Stage 10.2B evidence stop, the operator
  explicitly approved Stage 10.3 on 2026-12-02. The approved boundary is
  analysis and codification only: reuse the existing isolated-database report,
  rerun the exchange-free/database-free baseline from a clean checkout,
  quantify variance, rank confirmed/deprioritized/unknown candidates, propose
  provisional reference-host budgets and one conditional first optimization,
  reconcile documentation/graph evidence, validate, commit, and stop.
- Explicit non-goals: no isolated- or production-database rerun, production
  instrumentation, runtime code, schema, protocol, UI, configuration,
  deployment, Resume, exchange call, order mutation, runtime restart,
  process extraction, accepted production SLO, recurring timing gate,
  optimization implementation, `products.json` edit/stage, or Git push.
- Evidence provenance: the clean no-database rerun at `a730a4da` used Python
  3.14.8/Linux, five repetitions, four passing workloads, zero violations,
  and report SHA-256
  `8d9fd885119f40d6368e37347d3879f589b45461e3f45fc7037bbf0ea867ac1a`.
  Its p95 wall-time drift from the earlier run was -10.0% public ticker,
  -0.6% keyed dispatch, -0.6% REST admission, and 0.0% operator publication;
  across-repetition wall CV ranged from 0.16% to 4.22%. The existing
  isolated-database report has matching file/stdout SHA-256
  `aac44767c07dc94ce42c2eb39f8ade90007f7da4813306e89725afb7fba560ac`,
  five passing repetitions, zero violations, and wall CV from 0.86% to 5.42%,
  but honestly records a dirty Stage 10.2B worktree and has no clean cross-
  session rerun.
- Ranking conclusion: the 25-order private durable path is the largest
  canonical steady-state surface at 108.342 ms batch p95 and 4.334 ms/order,
  but its internal cause is not attributed. Shared-cursor contention is
  confirmed under pressure (8.416 ms lock-wait p95, 86.1% of end-to-end p95),
  but its causal share of private-path latency is unproven. Lifecycle backlog
  delivery, keyed dispatch, operator publication, REST admission, and restart
  measurements are intentionally configured or fixture-confounded and do not
  justify optimizing their largest raw p95. No process-split trigger exists.
- Provisional outcome: exact-workload reference-host ceilings are proposed in
  the accepted performance design, but they are neither production SLOs nor
  recurring gates. The smallest coherent conditional candidate is a bounded
  post-commit lifecycle wake hint with the one-second durable poll retained as
  fallback. It is not optimization-ready because the current fixture uses a
  5 ms poll and starts the worker after backlog creation; a separately approved
  production-equivalent idle-dispatcher confirmation case must come first.
- Closeout validation: the clean five-repetition no-database baseline passed
  four workloads with zero violations; `./scripts/run_tests.sh` passed 2,223
  tests with 11 intentionally deselected in 20.23 seconds; JSONL parsing and
  diff checks passed; and the isolated clean-product repository graph passed
  with 441 files, 12,404 symbols, 1,772 indexed tests, 223 semantic records,
  zero mismatches, and zero findings. The task stops for the operator to decide
  whether to approve the confirmation harness. No Stage 10.4 implementation
  follows implicitly.

- Workflow stage: `COMPLETE` for Stage 10.2B, the isolated-test-database and
  recovery performance baseline. The required evidence-review stop is active
  before Stage 10.3 analysis or any optimization.
- Active objective: extend the Stage 10 baseline with attributable shared-
  cursor contention, lifecycle backlog/delivery, private event-to-durable
  quiescence, and restart/recovery measurements while preserving every
  existing correctness, ordering, durability, and recovery owner.
- Implementation approval: after the Stage 10.2A evidence stop and focused
  Stage 10.2B plan, the operator explicitly approved Stage 10.2B
  implementation on 2026-12-02. The approved boundary includes one
  `performance-baseline/v1` isolated-database runner and launcher under
  `scripts/`; reuse/refactoring of the existing cancellation-pipeline and
  user-recovery harness paths where required to avoid duplicate behavior;
  controlled test-database mutation and workload-owned UUID cleanup; complete
  regression coverage, documentation, graph reconciliation, smoke plus at
  least five baseline repetitions, validation, and the task-ending commit.
- Approved safety boundary: use only the existing loopback test-database
  contract and production-port refusal; make exchange clients impossible;
  exclude fixture/schema setup, warm-up, and teardown from measured
  wall/CPU/throughput windows; fail the report on incomplete durable rows,
  undrained queues, lost ordering/recovery evidence, resource leaks, or cleanup
  residue. Existing owners retain their locks and transaction boundaries;
  harness timing must not widen either.
- Explicit non-goals: no production database or credential access, live
  Coinbase work, Resume, placement, cancellation, runtime restart, production
  instrumentation, runtime/schema/protocol/UI/configuration/deployment change,
  performance SLO, bottleneck ranking, optimization, process extraction,
  manual row repair, reset, `products.json` edit/stage, Git push, or Stage
  10.3 work.
- Known risk and control: database and recovery timings are host-sensitive and
  may vary with the local PostgreSQL cache. Stage 10.2B records bounded raw
  attribution and correctness evidence only; it does not convert one host
  snapshot into an SLO or optimization conclusion. The pre-existing
  `products.json` modification also makes an in-place graph check differ, so
  final graph evidence must be verified against an isolated clean-product
  checkout without modifying the operator-owned file.
- Implementation evidence: `scripts/performance_database_baseline.py` and its
  pinned Python 3.14 launcher add one shared-report-contract runner for actual
  shared-cursor contention, canonical lifecycle commit and dispatcher
  delivery, the existing private cancellation pipeline through durable
  quiescence, and the existing restart/recovery scenario. The latter two were
  factored into shared fixtures rather than duplicated paths. Regression
  contracts enforce exact persistence, ordering, cleanup, offline execution,
  production-port refusal, at least five baseline repetitions, and launcher/
  output equivalence.
- Measurement evidence: the smoke profile passed, followed by five baseline
  repetitions on Python 3.14.8/Linux with report schema
  `performance-baseline/v1` and zero violations. Shared-cursor lock-wait
  p50/p95 was 3.787/8.416 ms and transaction-hold p50/p95 was 1.186/1.296 ms;
  lifecycle creation-to-delivery p50/p95 was 53.358/67.092 ms; 25-order
  private-event batches reached durable quiescence at p50/p95
  102.490/108.342 ms; and restart snapshot recovery p50/p95 was
  95.279/102.009 ms. All generated rows were exact, queues and claims drained,
  restart continuity held, cleanup removed only generated UUID rows, exchange
  calls were zero, and maximum net thread/file-descriptor growth was zero.
- Closeout validation: changed Python compilation, Bash syntax, focused smoke,
  the backward-compatible recovery launcher, strict baseline report/output
  comparison, and diff checking pass. The complete local non-external gate
  passes 2,223 tests with 11 external tests deselected. Repository-graph
  build/check also passes in an isolated clean-product checkout with 441
  files, 12,400 symbols, 1,772 indexed tests, 223 semantic records, and zero
  findings or mismatches. This durable completion record is included in the
  task-ending closeout commit.
- Next three actions: preserve this evidence-review stop; obtain separate
  approval for Stage 10.3 analysis if bottleneck ranking and SLO proposals are
  desired; only after that analysis, separately plan and approve one measured
  optimization. No runtime optimization follows implicitly.

- Workflow stage: `COMPLETE` for Stage 10.2A, the no-database attributable
  performance baseline harness. Stage 10.2B was subsequently completed under
  separate approval as recorded above; Stage 10.3 analysis and optimization
  remain unauthorized.
- Active objective: finish the original consistency-and-speed objective by
  establishing a reproducible component-level baseline, ranking measured
  bottlenecks, and optimizing one reviewed bottleneck at a time without
  weakening correctness, ordering, durability, backpressure, or recovery.
- Completed approval boundary: on 2026-12-02 the operator explicitly approved Stage
  10.2A implementation after separately accepting the Stage 10.1 measurement
  plan. The approved implementation is limited to harness/reporting utilities
  and a Bash launcher under `scripts/`; deterministic no-database public-ticker,
  keyed-dispatch, fake-REST-admission, and operator-publication workloads;
  smoke calibration plus at least five baseline repetitions; regression tests,
  documentation, graph reconciliation, complete validation, and the task
  commit. It does not authorize a production owner change, production
  instrumentation, test/production database mutation, live exchange work,
  Resume, placement, cancellation, UI/protocol/schema/configuration/deployment
  change, process extraction, runtime restart, or optimization. The completed
  implementation stayed inside that boundary.
- Accepted implementation risks and controls: benchmark timing is host- and
  load-sensitive, so Stage 10.2A establishes attribution and variance rather
  than fixed speed thresholds. Reports must include commit/dirty/platform/CPU,
  workload parameters, warm-up/repetition/sample counts, deterministic
  nearest-rank percentiles, resource evidence, and correctness assertions.
  Fake transports and injected sinks make exchange and database access
  impossible, timing collection remains bounded, and this stage stopped for
  separate review before the subsequently approved Stage 10.2B work recorded
  above. Optimization remains separately gated.
- Verified motivation: modular-monolith checklist items 1 through 9 are
  complete, but their completion proves structural ownership and consistency,
  not speed. No current accepted artifact records comparable before/after
  component latency distributions, throughput, resource budgets, or
  performance SLOs. Stage 9.4 explicitly requires measured contention,
  backlog, resource, availability, trust-zone, scaling, or release-cadence
  evidence before process extraction.
- Investigation evidence: the repository already had exchange-free
  cancellation-pipeline, cancellation-publication, and private-feed recovery
  stress harnesses with whole-run wall/CPU/memory/resource bounds. Current
  public-feed and private-feed health expose bounded queue/counter state;
  lifecycle health exposes durable backlog age/count. At investigation time,
  queue wait versus service time, lock wait/hold time, database transaction
  duration, lifecycle delivery latency, REST read-admission delay, operator
  fanout cost, and percentile distributions were not attributable; the
  completed Stage 10.2A/10.2B harnesses now provide bounded attribution for
  the approved workloads without changing production owners.
- Candidate boundary, not conclusion: the broad ticker critical section, the
  shared PostgreSQL cursor/transaction lock, lifecycle delivery, and serialized
  REST read admission are measurement candidates. None is yet proven to be the
  dominant end-to-end bottleneck, so speculative optimization is forbidden.
- Current design authority: the `ACCEPTED`
  `design_specs/PERFORMANCE_BASELINE_AND_OPTIMIZATION.md` records the Stage 10
  objective, invariants, staged plan, acceptance criteria, and open decisions.
  Separately recorded operator approvals activated and completed its Stage
  10.2A no-database and Stage 10.2B isolated-test-database boundaries only.
- Implementation conclusion: the harness-first boundary leaves production
  owners untouched. Stage 10.2A adds one versioned JSON report contract plus
  no-database public-ticker, keyed-dispatch, fake-REST-admission, and existing
  operator-publication workloads. Stage 10.2B separately extended the
  isolated-test-database cancellation/recovery foundation for cursor,
  lifecycle, durable-quiescence, and restart attribution. Fixed speed SLOs,
  bottleneck ranking, production metrics, and optimization wait for separately
  approved Stage 10.3 evidence analysis.
- Stage 10.2A implementation evidence: `scripts/performance_reporting.py`
  provides bounded nearest-rank percentile/resource reporting and strict JSON;
  `scripts/performance_baseline.py` runs deterministic public-ticker,
  `KeyedSerialDispatcher`, fake REST-admission, and operator-publication
  workloads; and `scripts/run_performance_baseline.sh` enforces the pinned
  Python 3.14 environment. Regression contracts cover invalid samples,
  summarized reports without raw timing samples, exclusion of fixture
  setup/warm-up/teardown from wall/CPU/throughput, launcher/output equivalence,
  workload correctness, offline source boundaries, and the five-repetition
  floor. No runtime owner, database, exchange, UI, protocol, schema,
  configuration, or deployment path changed.
- Stage 10.2A measurement evidence: the default smoke profile passed, followed
  by the required five-repetition default baseline on Python 3.14.8/Linux with
  report schema `performance-baseline/v1`, four passing workloads, and zero
  violations. Fixture setup and warm-up were excluded from wall/CPU/throughput,
  with teardown outside the timing window and before net resource-growth
  accounting. Aggregate per-repetition wall-time p50/p95 values were
  3.313/3.610 ms for public ticker, 269.148/270.066 ms for keyed dispatch,
  32.036/32.101 ms for fake REST admission, and 73.845/76.352 ms for operator
  publication. Every ordering, concurrency, recovery, bounded-state,
  quiescence, and no-I/O assertion passed; maximum thread and file-descriptor
  growth were zero. These values are an attributable snapshot, not accepted
  SLOs or authorization to optimize.
- Stage 10.2A closeout validation: the complete local non-external gate passes
  2,219 tests with 11 external tests deselected. Changed Python compilation,
  Bash syntax, focused harness regression coverage, strict JSON comparison,
  diff checking, and repository-graph build/check pass. The reconciled graph
  records 438 files, 12,341 symbols, 1,768 indexed tests, and 223 semantic
  records with zero findings or mismatches.
- Stage 10.0 closeout evidence: the objective, evidence inventory, attribution
  gaps, staged approval boundaries, acceptance contract, and explicit
  post-modularization checklist are durably recorded. The repository graph has
  a dedicated `task:performance_optimization` route that resolves both its
  exact ID and the `performance baseline` query to the draft design and current
  implementation evidence. The complete local non-external gate passes 2,211
  tests with 11 external tests deselected, and graph build/check passes with
  zero findings or mismatches.
- Historical next step: Stage 10.2B isolated-test-database measurement was
  separately approved and completed as recorded above. The current boundary
  remains stopped before Stage 10.3 ranking/SLO analysis, which still requires
  separate approval. No runtime optimization follows implicitly.

- Workflow stage: `COMPLETE` for the narrow terminal, externally created,
  base-sized market-order exact-reconciliation boundary. After approving the
  investigation and plan, the operator explicitly approved implementation,
  complete validation/documentation/graph closeout, the canonical paused
  restart with authenticated Coinbase reads and natural reconciliation
  writes, and the combined signed-fee/blocker task commit on 2026-12-02.
- Implementation evidence: the canonical reconciliation parser now returns
  typed order terms and admits only the approved terminal external base-sized
  market shape with nullable accepted price. Stable signatures include order
  type and nullable price; external fills suppress automation; unsupported or
  contradictory market evidence retains the approved retry/quarantine policy.
  First external execution-state creation persists only an actually observed
  optional limit price, never a parent average-price fallback. No schema or
  parallel reconciliation path was added.
- Completion validation evidence: the complete local non-external gate passes 2,211
  tests with 11 external tests deselected. This includes external-market
  convergence, nullable-price two-pass persistence, external accounting-only
  callbacks, internal-market quarantine, unsupported quote sizing,
  nonterminal retry, durable size/price conflict, quote-sized fill rejection,
  and external terminal no-follow-up coverage. Changed-Python compilation, both
  JSON fixture checks, diff checking, all 115 operator-console tests, lint,
  strict typecheck, deterministic protocol declarations, production build, and
  two-asset verification pass. The isolated clean-product repository graph
  build/check records 433 files, 12,202 symbols, 1,761 indexed tests, and 222
  semantic records with zero findings or mismatches.
- Paused restart evidence: canonical `python -m main` startup used the
  setup-generated loopback access contract with `ENGINE_START_PAUSED=true`.
  Runtime health is stable `PAUSED` with admission closed, zero in-flight work,
  healthy lifecycle storage, zero lifecycle quarantines, a verified two-asset
  console, and an exact `127.0.0.1:8765` listener. The target external market
  order naturally committed 25 unique base-sized fills totaling 700, exact
  commission 285.516600, two stable passes, `CONVERGED/APPLIED`, parent
  `FILLED`, nullable accepted price, and one immutable `EXTERNAL_ORDER`
  no-child decision. Seven other startup drift rows converged as cancelled;
  execution quarantine count is zero. The runtime remains paused and running.
- Closeout boundary: the combined signed-fee and market-blocker changes are
  ready for their approved task-ending commit. The runtime-generated
  `products.json` key-order change remains unstaged and untouched; no push,
  resume, placement, cancellation, edit, bypass, or manual row repair occurred.
- Investigation approval: on 2026-12-02 the operator approved a focused
  read-only review of external placement
  `145080cf-361c-4669-b464-3344cedbd4b8`, its sanitized Coinbase Get Order
  configuration, and the startup reconciliation boundary. This approval does
  not authorize source implementation, execution-state mutation, order
  placement/cancellation, reconciliation bypass, resume, or database repair.
- Verified exchange evidence: the exact Get Order response identifies a
  settled `FILLED` `MARKET` order with one
  `market_market_ioc` configuration, positive base size 700, no limit price,
  25 fills, filled size 700, and total fees 285.5166. A bounded order-filtered
  List Fills read returned one complete page with 25 unique base-sized `FILL`
  entries, aggregate size 700, matching VWAP, and matching commission. All
  exchange, client, product, and side identities match the durable row.
- Verified fault boundary: `ExecutionReconciler._venue_order_terms` accepts
  only exactly one configuration containing both `base_size` and
  `limit_price`; both aggregate signatures and summary construction require a
  positive accepted limit price. The response is therefore rejected before
  any exact fill or terminal effect can commit even though the existing model
  and schema already permit a nullable accepted limit price.
- Verified durable state: this external row remains parent `OPEN`, provisional
  `FILLED`, sync `RETRY`, effect `NONE`, with null accepted price, zero exact
  fill-ledger rows, zero terminal-decision rows, and 30 retries. Among 105
  external execution rows it is the only null-price row and the only such
  active work item. The runtime remains stopped and the listener unbound.
- Investigation conclusion: this is the explicitly deferred base-sized
  external-market-order exact-semantics gap, not a signed-fee regression,
  shared REST throttling fault, schema defect, or broad external-order
  ingestion failure. The safe next stage is a narrow design for terminal,
  externally created, base-sized market orders through the existing exact
  reconciliation path; quote-sized markets, internal market orders, new
  placement behavior, and manual data repair remain outside that boundary.
- Planning evidence: all other 104 external execution rows have an observed
  limit order type, a positive observed limit price, and a positive stored
  venue price. However, the current first-observation insert derives an
  external venue price from `order_parent.price`, which can be an average fill
  price for a terminal market snapshot. A parser-only patch would therefore
  leave future market observations vulnerable to false limit-price evidence.
- Proposed behavior contract: parse exactly one unambiguous base-sized venue
  configuration into typed order terms; retain the current positive-price
  limit path; additionally admit a price-less market configuration only when
  Coinbase reports `MARKET`, the durable row is externally created, REST
  status is terminal, the accepted base size exactly matches durable state,
  durable accepted price is null, and every exact fill remains base-sized.
  Include order type and nullable price in the stable aggregate signature.
- Proposed safety/failure contract: an internally owned market
  configuration, positive durable market price, changed market size, identity
  conflict, or quote-sized exact fill quarantines and pauses. A quote-sized or
  otherwise unsupported market configuration and a nonterminal market order
  remain incomplete/retry evidence and continue to fail startup closed. No
  market venue-term revision or manufactured limit price is allowed.
- Proposed implementation surface: update only the canonical parser and exact
  reconciler in `business/execution_reconciliation.py`; make first external
  execution-state creation use the observation's actual optional limit price
  rather than `order_parent` average-price fallback in `database/order.py`;
  suppress automation callbacks for every externally created exact fill while
  retaining accounting hooks; add regression/database/lifecycle coverage in
  the existing execution-reconciliation and terminal-follow-up suites; and
  reconcile relevant architecture, data-model, execution-core, module,
  testing, agent-state, and repository-graph evidence. Existing enums and
  optional summary/schema fields are reused; no schema or protocol type is
  added.
- Proposed existing-data and deployment contract: no manual row rewrite or
  migration. After the complete local gate and task commit are ready, perform
  one canonical paused restart. Startup may make authenticated Coinbase reads
  and naturally commit this order's 25 exact fills, two-pass convergence,
  parent terminal projection, and immutable `EXTERNAL_ORDER` decision. Verify
  those records, the bound localhost listener, and continued `PAUSED` state;
  never resume, place, cancel, or edit an order. Keep runtime-generated
  `products.json` unstaged and untouched by repository edits.
- Proposed closeout boundary: because the already-approved signed-fee task is
  uncommitted and overlaps reconciliation, tests, living documentation, and
  generated graph state, close both the signed-fee work and this startup
  blocker in one fully validated task-ending commit after the paused restart.
  Partially staging either behavior would leave graph evidence inconsistent
  with its source snapshot. No push is proposed.
- Proposed acceptance evidence: market success, internal-market quarantine,
  unsupported quote sizing, nonterminal retry, size/price conflict, external
  no-automation, null-price persistence despite a positive average-price
  parent, nullable-price two-pass fill persistence, and external terminal
  no-follow-up coverage; then `./scripts/run_tests.sh`, changed-source compile
  and fixture checks, `git diff --check`, graph rebuild/check, paused runtime
  convergence, final diff/staging review, and the combined task commit.
- Explicit non-goals for the proposed implementation: no engine-created market
  orders, quote-sized market support, market edit/revision support, prospective
  rebate credit, UI/API/CLI/protocol/schema/setup change, new reconciliation
  path, bypass, manual database repair, reset, destructive action, Resume,
  exchange mutation, `products.json` edit/stage, or Git push.
- Active objective: accept finite signed maker schedules and realized fee
  evidence without ever crediting an unrealized rebate in pre-trade
  profitability.
- Approval: after the read-only fee-schedule, profitability, private-feed,
  authoritative REST, persistence, schema, lot-accounting, deployment, and
  current-database review, the operator explicitly approved implementation,
  complete validation/documentation/graph/commit closeout, the one-time local
  additive schema migration, and runtime restart on 2026-12-02.
- Approved behavior and subsystems: preserve a signed finite maker rate in the
  filtered fee snapshot and telemetry while keeping taker rates nonnegative;
  floor prospective percentage-fee validation at zero before product/regime
  cushions; retain mandatory fixed futures fees; admit finite signed
  `total_fees` only at the provisional private-feed fee boundary; admit finite
  signed REST fill commission and order fee aggregates; persist signed
  realized commission exactly; remove only the legacy
  `fill_ledger_fees_check` constraint idempotently without rewriting rows; and
  let existing lot accounting consume realized signed evidence. Add complete
  success/failure/migration/accounting coverage and reconcile living docs and
  graph evidence.
- Explicit non-goals: no prospective rebate credit, negative taker rate,
  weakened validation for prices/sizes/counts/holds, Coinbase call, order
  placement/cancellation/resume, UI/API/protocol change, database reset or row
  rewrite, `products.json` edit, Git push, or unrelated fee-model redesign.
- Accepted risk boundary: current Coinbase public documentation types fee-rate
  and commission fields but does not promise a negative-rate contract or
  numeric lower bound. The implementation therefore admits signed finite
  evidence conservatively, records raw signed values, and values rebates only
  after authoritative realization. The existing provisional fee high-watermark
  remains a nonnegative conservative summary; immutable observation audit and
  exact REST state retain signed evidence.
- Implementation and validation evidence: maker schedules now admit finite
  signed rates while taker schedules remain nonnegative; pre-trade validation
  floors prospective rebates at zero and retains mandatory fixed futures fees;
  provisional WebSocket and authoritative REST boundaries preserve signed fee
  evidence with exact aggregate matching; the exact fill ledger accepts signed
  realized commission; and lot accounting consumes negative commission as a
  rebate. The complete local non-external suite passes 2,203 tests with 11
  external tests deselected. Changed-Python compilation, JSON fixture parsing,
  and diff checking pass. The approved additive local migration preserved all
  76 fill-ledger rows and removed only `fill_ledger_fees_check`.
- Restart blocker: the prior PID 411156 stopped cleanly, but the canonical
  paused restart failed closed before binding the listener. Existing external
  placement `145080cf-361c-4669-b464-3344cedbd4b8` is locally OPEN and
  externally created while immutable WebSocket audit already reports FILLED
  size 700 with 25 fills. Startup exact reconciliation cannot converge because
  Coinbase Get Order does not contain exactly one supported base-sized limit
  configuration. No runtime is listening and admission never opened. Resolving
  or changing that pre-existing execution state/parser boundary is outside the
  signed-fee approval and requires a separately approved focused review; it
  must not be bypassed or repaired by deleting execution evidence.

- Workflow stage: `COMPLETE` for approved Operator Toolbox Safety Stage 3F
  final-contract hardening.
- Completed objective: replaced the remaining transitional
  capability-manifest allowances with one final reviewed-retained, debt-free
  contract that requires sanitized target disclosure before every retained
  tool's first external database or Coinbase side effect.
- Approval: after a read-only audit of all four retained tools, their callers,
  manifests, schemas, and tests, the operator explicitly approved the complete
  Stage 3F implementation, validation, documentation, graph, and commit scope
  on 2026-12-02.
- Approved behavior and files: upgrade the capability schema and manifest to a
  versioned final contract; replace candidate and `not_enforced` states;
  structurally require empty observable debt; preserve no execution authority
  and the static-analysis limitations; add final-contract and candle ordering
  coverage; reconcile toolbox/design/testing/checklist documentation and
  repository-graph evidence; validate completely; and commit without absorbing
  the pre-existing `products.json` modification.
- Explicit non-goals: do not import or execute an operator tool, contact
  Coinbase, open or mutate a live database, run reset/deployment, change any
  retained tool implementation or supported caller, grant execution authority,
  add a CLI or console command, change negative-maker/rebate behavior, edit
  runtime/UI/API/protocol/schema behavior, restart the unchanged runtime, push
  Git history, or modify `products.json`.
- Accepted risk boundary: the manifest remains static governance rather than a
  credential sandbox or runtime target verifier. Its explicit limitations for
  credential isolation, dynamic dispatch, reflection, runtime target identity,
  and transitive side effects remain truthful after Stage 3F.
- Validation evidence: the complete local non-external suite passes with
  2,186 tests and 11 external tests deselected. Final-contract regression and
  candle ordering coverage pass without importing or executing an operator
  tool or contacting Coinbase or a live database. Changed-Python compilation,
  diff checking, clean release validation, and repository-graph build/check
  complete the approved closeout gate.

- Workflow stage: `COMPLETE` for the approved private remote operator-access
  boundary.
- Completed objective: keep the Python operator listener exactly loopback-only
  while making the unified browser console available through persistent,
  private Tailscale Serve HTTPS/WSS with application identity, Origin, RPC
  capability, connection, message, queue, and request-rate enforcement.
- Approval: after the remote-browser deployment boundary was reviewed, the
  operator explicitly approved the complete implementation, setup/deployment,
  documentation, validation, commit, and canonical-runtime restart scope on
  2026-12-01 and confirmed localhost-only plus persistent setup rather than an
  ad hoc host configuration.
- Implemented scope: one shared `OperatorAccessPolicy` authenticates exact
  Tailscale logins and HTTPS origins; browser capabilities exclude runtime
  Pause and Shutdown and are rechecked server-side; a random local health
  principal is status-only and excluded from browser fanout; the transport
  binds only `127.0.0.1`, limits browser connections/messages/queues/rates, and
  serves hardened same-origin assets. Setup idempotently installs and verifies
  private Tailscale Serve, rejects authoritative `AllowFunnel` state, persists
  the current Linux account as Tailscale operator when needed, and writes an
  ignored owner-only access contract. Deployment requires that contract,
  rechecks Serve/Funnel state, and starts paused with an ephemeral health
  credential. Living documentation and deployment/test coverage describe the
  remote-browser workflow.
- Explicit non-goals: no public Funnel or custom public proxy, direct tailnet
  or wildcard Python bind, browser Pause/Shutdown, Coinbase order/intervention/
  recovery/cleanup command, database/schema mutation, production reset,
  `products.json` edit, Git push, or tailnet ACL mutation. Tailnet policy
  remains an administrator-owned first authorization layer.
- Baseline and preserved user state: implementation began from `prod` at
  `c65c2be7`; the pre-existing runtime-generated `products.json` modification
  remains unstaged and untouched. Old canonical PID 396103 received SIGINT,
  exited, and released its former `100.67.27.6:8765` listener. Canonical
  `./.venv/bin/python3.14 -m main` now runs as PID 411156 on only
  `127.0.0.1:8765`.
- Completion evidence: Tailscale operator `sgroom`, mode-`0600`
  `.local/operator-access.env`, private tailnet-only Serve URL
  `https://coinbase-base.tail08d4ab.ts.net/`, and absent authoritative
  `AllowFunnel` all verify. Direct `100.67.27.6:8765` fails while local health
  and private HTTPS succeed. A real WSS browser bootstrap reports exact
  `PAUSED`, advertises Resume but not Pause/Shutdown, and a raw browser Pause
  request is denied as `METHOD_NOT_FOUND`. Authenticated runtime health proves
  admission closed, no stop or pending startup transition, zero in-flight
  work, lifecycle worker/storage healthy, zero undelivered work, and zero
  quarantines. The complete local gate passes 2,184 tests with 11 external
  tests deselected; frontend protocol/lint/typecheck, all 115 Vitest cases, and
  production build pass with manifest
  `6d485a9823d739bfabe43783ea6368617fdef696c995f6f4bfdfad461ea7c215`.
  Repository-graph write/check passes with 433 files, 12,167 symbols, 1,743
  indexed tests, and 222 semantic records, with no mismatches, parse findings,
  fatal errors, or history-snapshot errors. No live trading mutation was sent.

- Workflow stage: `COMPLETE` for approved unified operator-console Stage 6B
  production cutover.
- Completed objective: close the final operator-visible parity defects, retire the
  two standalone HTML prototypes and their exclusive tests, and make the
  TypeScript console the only supported browser operator client.
- Approval: after a read-only Stage 6B production-parity and deletion audit,
  the operator explicitly approved the proposed implementation boundary on
  2026-12-01, including prototype deletion, one task-ending commit, and a
  graceful canonical-runtime restart.
- Implemented behavior and scope: make percentage movement and anchor-distance
  units explicit in the composer and immutable review; expose failed and
  not-attempted span rungs with correlated server error details; preserve both
  typed move-reason choices in the Move Revealed review; correct the deferred-
  policy compatibility copy; migrate meaningful page-only assertions into
  focused Vitest coverage; delete `ui_stealth_orders_manager.html`,
  `ui_order_span_builder.html`, their three exclusive regression files, and
  the three page-only tests embedded in retained regression modules; add an
  absence contract; reconcile living docs, test indexes, tracking state, and
  repository-graph evidence; run the canonical frontend, complete local,
  regression, release, graph, and static-asset gates; create one cutover
  commit; and restart the canonical runtime with exact `PAUSED` verification.
- Accepted cutover decisions: retain the unified console's safer zero automatic
  replacement/target-movement defaults and three-rung span default; retire
  browser-local draft history and speculative calculators; retain historical
  decoding/import compatibility for deferred policies while rejecting new
  unsupported originations; and preserve every backend RPC and schema member.
- Explicit non-goals: no backend, protocol, schema, database, exchange, order,
  intervention, recovery, cleanup, production-data-reset, Git-push, browser
  Pause/Shutdown, deferred-policy repair, or `products.json` change. The
  unauthenticated trusted-boundary transport remains a separately documented
  risk and is not expanded by this local browser-client cutover.
- Baseline and preserved user state: implementation began from `prod` at
  `4e67f7a7`; the pre-existing runtime-generated `products.json` modification
  remains unstaged and untouched. Canonical runtime PID 391540 received SIGINT,
  exited, and released port 8765. The same canonical
  `./.venv/bin/python3.14 -m main` command now runs as PID 396103 on
  `100.67.27.6:8765`.
- Completion evidence: canonical frontend validation passes deterministic
  protocol generation, ESLint, strict typecheck, all 115 Vitest cases,
  production build, and two-asset verification with manifest
  `6d485a9823d739bfabe43783ea6368617fdef696c995f6f4bfdfad461ea7c215`.
  The complete local non-external gate passes 2,174 tests with 11 external
  tests deselected, including the mandatory regression suite. Repository-graph
  write/check and the clean candidate release wrapper pass. Post-restart HTTP
  and JSON-RPC health report the new manifest, exact `PAUSED` state, admission
  closed, zero in-flight work, a running lifecycle-delivery worker, no
  undelivered events, and no quarantines. No live order, intervention,
  recovery, cleanup, database, or exchange mutation was sent.

- Workflow stage: `COMPLETE` for approved unified operator-console Stage 6A
  safety parity.
- Completed objective: make the unified console safe enough for a later legacy
  cutover without deleting either retained HTML client in this stage.
- Approval: after a read-only Stage 6 parity and runtime-semantics review, the
  operator explicitly approved the proposed Stage 6A implementation boundary
  on 2026-12-01.
- Implemented behavior and scope: centralize conservative unresolved-exchange-
  exposure classification across strategy navigation, default selection,
  interventions, and cleanup review; preserve the narrow proven-closed
  external-cancellation exception; reject newly originated cumulative-volume,
  product-ratio, composite, and adaptive-sizing policies through the existing
  creation-policy boundary while retaining tolerant projection/hydration of
  historical rows; add authoritative condition, sizing, anchor, exposure,
  status, repricing, and fee-regime monitoring; migrate the meaningful legacy
  visibility matrix to TypeScript coverage; document that browser-local draft
  history and speculative calculators will not be migrated; reconcile living
  documentation and repository-graph evidence; run complete validation; create
  one task-ending commit; and restart the canonical runtime while keeping it
  `PAUSED`.
- Evidence motivating the boundary: the unified active predicate omits
  terminal unresolved quantity and ambiguous-placement cases covered by the
  retained manager; live ticker snapshots do not supply cumulative-volume
  `trade_volume` or product-ratio paired prices; adaptive reveal sizing calls
  manager providers that currently return fixed placeholder values (zero
  recent volume and baseline 1000); and composite evaluation retains the same
  separately deferred compatibility semantics.
- Explicit non-goals: no Stage 6B deletion of
  `ui_stealth_orders_manager.html` or `ui_order_span_builder.html`; no repair of
  cumulative-volume, product-ratio, composite, or adaptive market-data
  semantics; no schema/database mutation; no live order creation,
  cancellation, cleanup, exchange activity, deployment, production-data reset,
  `products.json` edit, Git push, runtime Pause/Shutdown browser controls, or
  automatic replay of an operator command.
- Baseline and preserved user state: implementation began from `prod` at
  `06632fba`; the pre-existing runtime-generated `products.json` modification
  remains unstaged and untouched. Canonical runtime PID 382449 received SIGINT,
  exited cleanly, and released port 8765. After the surrounding tool-server
  restart ended the first replacement attachment, the same
  `./.venv/bin/python3.14 -m main` command was started again and now runs as
  PID 391540 in attached session 3275 on `100.67.27.6:8765`.
- Completion evidence: canonical frontend validation passes deterministic
  protocol generation, ESLint, strict typecheck, all 112 Vitest cases,
  production build, and two-asset verification with manifest
  `a84fd6b81e7dda766bee27399daccf0721c2a59e36ae4fe2c3ba292903a7541b`.
  The mandatory regression gate passes 1,350 tests; the complete local Python
  gate passes 2,209 tests with 11 external tests deselected. Repository-graph
  validation records 435 files, 12,294 symbols, 1,752 indexed tests, and 222
  semantic records with no mismatches, parse findings, fatal errors, or
  history-snapshot errors. Post-restart HTTP and JSON-RPC health report the new
  manifest, exact `PAUSED` state, admission closed, zero in-flight work, a
  running lifecycle-delivery worker, no undelivered events, and no
  quarantines. The clean-worktree release wrapper also passes its locked
  frontend, complete non-external Python, repository-graph, diff, and final
  cleanliness checks. No live order, intervention, recovery, cleanup, or
  exchange mutation was sent.

- Workflow stage: `COMPLETE` for approved unified operator-console Stage 5D.
- Completed objective: add one independently reviewed destructive Clear All
  workflow to the unified console through the existing typed
  `v1.stealth.clear_all` and `ExecutionCore` behavior path.
- Approval: after Stage 5C completion and a focused current-checkout review of
  the existing guarded cleanup contract, the operator explicitly approved the
  proposed Stage 5D implementation boundary on 2026-12-01.
- Approved behavior and scope: expose Clear All only from a live bootstrapped
  session with authoritative runtime, strategy-family, and lifecycle-delivery
  evidence; freeze the displayed affected-order identities and material
  runtime/lifecycle facts in a separate immutable review; disclose that the
  command first stops automation and requests canonical exchange cancellations,
  may remain blocked until authoritative settlement, deletes only guarded
  operational rows, and retains durable audit evidence; recheck the review
  gate immediately before send; never optimistically remove projections; and
  permit deliberate exact-review resend only after a proven pre-send failure.
  A sent, malformed, disconnected, timed-out, or otherwise indeterminate
  outcome is never replayed.
- Completed implementation boundary: TypeScript operator session, one Clear
  All controller/view workflow, console composition/styles, focused Vitest
  wire, controller, and DOM coverage, living operator documentation, agent
  state, and repository-graph evidence. The existing Python handler, schema,
  `ExecutionCore`, bridge, manager, database transaction, exchange behavior,
  and retained legacy caller remain the single unchanged backend behavior path.
- Explicit non-goals: no runtime Pause or Shutdown, no Stage 6 legacy-client
  removal/cutover, no backend/schema/database/exchange behavior change, no live
  Clear All invocation during implementation or validation, no production-data
  reset, no `products.json` edit, and no Git push.
- Baseline and preserved state: implementation began from `prod` at
  `1135fd74`; the pre-existing runtime-generated `products.json` modification
  remains unstaged and untouched. Canonical runtime PID 377912 received SIGINT,
  exited cleanly, and released port 8765. The same
  `./.venv/bin/python3.14 -m main` command now runs as PID 382449 in attached
  session 78770 on `100.67.27.6:8765`.
- Completion evidence: canonical frontend validation passes deterministic
  protocol generation, ESLint, strict typecheck, all 86 Vitest cases,
  production build, and two-asset verification with manifest
  `163722e80eedc35ed1e880a510a1837ccd571456f926fcf26a3965f6b4191028`.
  The mandatory regression gate passes 1,348 tests; the complete local Python
  gate passes 2,203 tests with 11 external tests deselected. Repository-graph
  validation records 432 files, 12,273 symbols, 1,751 indexed tests, and 222
  semantic records with no mismatches, parse findings, fatal errors, or
  history-snapshot errors. Post-restart HTTP and JSON-RPC health report the new
  manifest, exact `PAUSED` state, admission closed, zero in-flight work, a
  running lifecycle-delivery worker, no undelivered events, and no
  quarantines. No live Clear All request was sent.

- Workflow stage: `COMPLETE` for approved unified operator-console Stage 5B.
- Completed implementation objective: add independently reviewed root strategy-maintenance
  commands plus reviewed active-root backup export/import to the unified
  console through the existing typed operator session and `ExecutionCore`
  behavior paths.
- Approval: after the Stage 5A closeout and a focused current-checkout review
  separated maintenance/import-export from runtime recovery and destructive
  cleanup, the operator explicitly approved Stage 5B on 2026-12-01 and
  separately authorized restarting the existing runtime after validation and
  commit so it serves the rebuilt console assets.
- Approved behavior and scope: expose separate immutable reviews for original
  root target movement, original root future replacement ceiling, and root
  price-condition threshold/hold edits; permit those maintenance commands only
  while the live runtime reports `RUNNING` or `PAUSED`; expose lossless v2
  active-root export and creation-only v2/v1/legacy import with an immutable
  document review, visible lossy-v1 warning, per-entry partial results, and no
  automatic replay after a sent or unknown outcome; extend strict typed session
  result/identity validation; add focused frontend coverage; reconcile living
  documentation and repository-graph evidence; run the canonical frontend,
  mandatory regression, and complete local Python gates; create one task-ending
  commit; then gracefully restart the already-running canonical `python -m
  main` process and verify paused runtime/static-asset health.
- Explicit non-goals: no runtime Resume or lifecycle requeue (Stage 5C), no
  destructive Clear All (Stage 5D), no browser Pause/Shutdown, no legacy-client
  deletion or cutover before Stage 6, no backend/schema/database/exchange
  behavior change, no production-data reset, no `products.json` edit, and no
  Git push.
- Baseline and preserved state: implementation began from `prod` at
  `aab396be`. The pre-existing runtime-generated `products.json` modification
  remains unstaged and untouched. After the validated implementation commit,
  runtime PID 362702 received SIGINT, exited cleanly, and released port 8765.
  The same canonical `./.venv/bin/python3.14 -m main` command now runs as PID
  374678 in attached session 52374 on the configured hostname listener
  `100.67.27.6:8765`.
- Validation evidence: the canonical frontend gate passes deterministic
  protocol generation, ESLint, strict typecheck, all 61 Vitest cases,
  production build, and two-asset verification with manifest
  `13bb77c4fd400fa86d70dee7f533ab6e0162003eab520f399df6b9a08ea62283`.
  The mandatory regression gate passes 1,348 tests; the complete local Python
  gate passes 2,203 tests with 11 external tests deselected. Repository-graph
  validation records 424 files, 12,198 symbols, 1,751 indexed tests, and 222
  semantic records with no mismatches, parse findings, fatal errors, or
  history-snapshot errors. Post-restart health reports `PAUSED`, admission
  closed, zero in-flight work, a running lifecycle-delivery worker with no
  undelivered entries or quarantines, and two verified production assets with
  manifest
  `13bb77c4fd400fa86d70dee7f533ab6e0162003eab520f399df6b9a08ea62283`.

- Workflow stage: `COMPLETE` for approved unified operator-console Stage 5A.
- Completed objective: the Strategies view now provides immutable reviewed
  per-order Cancel, Rehide, reprice-now, and move-revealed interventions through
  the existing typed operator protocol and `ExecutionCore` behavior path.
- Approval: after a read-only blast-radius review separated per-order
  interventions from later recovery, maintenance, and destructive work, the
  operator explicitly approved Stage 5A on 2026-12-01.
- Implemented contract: every command targets `client_order_id`; the review
  freezes the selected projection fingerprint and any move fields; an
  unsubmitted review invalidates when selection or authoritative evidence
  changes; Cancel retains wind-down availability through `PAUSED` and
  `DRAINING`; Rehide, reprice-now, and move-revealed require `RUNNING`
  admission; accepted-pending remains distinct from terminal exchange truth;
  projection state is never changed optimistically; and only a proven
  pre-send failure permits deliberate resend of the exact frozen review.
  Unknown sent outcomes cannot be replayed.
- Explicit non-goals: no strategy maintenance or import/export (Stage 5B), no
  runtime Resume or lifecycle requeue (Stage 5C), no destructive Clear All
  (Stage 5D), no browser pause/shutdown control, no legacy-client removal
  before Stage 6, no backend/schema/database/exchange behavior change, no live
  Coinbase call, no runtime restart/deployment, no `products.json` edit, and no
  Git push.
- Baseline and preserved state: implementation began from `prod` at `e4a00ad6`.
  The pre-existing runtime-generated `products.json` modification remains
  unstaged and untouched. PID 362702 remains healthy on port 8765 and was not
  restarted; it continues serving its cached manifest
  `105e2c8c484c5ab94f302e60ee7bed06cf7e92d772730796321ac1b2a84e8b0b`
  until a separately approved restart loads the newly built assets.
- Completion evidence: the canonical frontend gate passes deterministic
  protocol generation, lint, strict typecheck, all 37 Vitest cases, production
  build, and two-asset verification with manifest
  `dbc5970134282f085b13edf96fedafb3d5481da9f3c6e6e83365e3b861589c8a`.
  The mandatory regression gate passes 1,348 tests; the complete local Python
  gate passes 2,203 tests with 11 external tests deselected. Repository-graph
  validation records 416 files, 12,113 symbols, 1,751 indexed tests, and 222
  semantic records with no parse findings, fatal errors, or history-snapshot
  errors.

- Workflow stage: `COMPLETE` for the approved self-contained pinned Node.js
  setup correction.
- Completed objective: `setup.sh` now provisions the exact `.node-version` and
  `package.json` Node/npm toolchain on a fresh supported Linux checkout before
  entering the existing canonical operator-console bootstrap path.
- Approval: after the current host proved that the Stage 2B setup path only
  validated an externally installed Node runtime, the operator explicitly
  directed this correction before further work on 2026-12-01.
- Implemented contract: one checksum manifest pins the official x86-64 and
  ARM64 Node archives plus the minimal-host Rocky `libatomic` packages. The
  bootstrap reuses exact existing pins, otherwise installs atomically under
  ignored `.local/node-toolchain/`, serializes overlapping installers, verifies
  every downloaded digest, requires the Rocky package signature when the
  fallback is needed, and generates a relocation-safe launcher. The canonical
  frontend entrypoint discovers that installation and retains sole ownership
  of npm bootstrap, validation, build, and asset verification.
- Explicit non-goals: no global package-manager or sudo mutation, no frontend
  feature/protocol change, no runtime restart or deployment, no database or
  exchange mutation, no `products.json` edit, and no Git push.
- Baseline and preserved state: `prod` at `e7395854`; the engine is already
  running from the separately approved operator action, and the pre-existing
  runtime-generated `products.json` modification remains unstaged and must
  stay untouched.
- Completion evidence: an isolated fresh-host exercise with the existing user
  Node removed from `PATH` downloaded and verified both artifacts, exercised
  the missing-`libatomic` fallback, and reported Node `v26.14.0` plus npm
  `11.21.3` through the canonical preflight. The frontend gate passes all 24
  Vitest cases, lint, strict typecheck, deterministic declarations, production
  build, and asset verification. The complete local non-external suite passes
  2,203 tests with 11 external tests deselected. Shell syntax and diff checks
  pass; the repository graph records 412 files, 12,065 symbols, 1,751 indexed
  tests, and 222 semantic records with no parse findings, fatal errors, or
  history-snapshot errors.

- Workflow stage: `COMPLETE` for the read-only Coinbase REST admission
  controller follow-up.
- Completed objective: the shared adapter now serializes wrapper-owned reads,
  consumes successful-response remaining/reset evidence, applies conservative
  spacing when that evidence is absent, and admits only one post-cooldown
  recovery read while retaining bounded HTTP-429 retries.
- Approval: after the paused smoke test produced recurring HTTP 429 responses
  while twenty distinct externally created orders entered exact terminal
  reconciliation, the operator approved the proposed focused implementation
  boundary by directing `continue` on 2026-12-01.
- Completed implementation surface: `external/coinbase_client.py` read-only
  admission, concurrency/rate-header regression coverage, living
  documentation, and reviewed repository-graph evidence/indexes. The complete
  local gate passed with 2,183 tests passed, 17 skipped, and 11 deselected.
- Explicit non-goals: no execution-reconciliation scheduling or stable-pass
  semantic change, no suppression of terminal observations, no worker-count
  change, no exchange mutation retry, no schema or production-data mutation,
  no runtime start/restart/deployment, no Coinbase smoke call, no operator UI
  work, no `products.json` edit, and no Git push.
- Baseline and preserved user state: implementation began from `prod` at
  `834e3444`; the runtime remains stopped, the durable exact-reconciliation
  queue was empty at the approved boundary, and the pre-existing
  runtime-generated `products.json` modification remains unstaged and
  untouched. A restart or authenticated smoke remains a separate
  operator-approved action.

- Workflow stage: `COMPLETE` for execution-ingestion and Coinbase REST
  backpressure hardening.
- Completed objective: price-less externally created order observations now
  initialize nullable venue price instead of violating the positive-price
  constraint; the account-fill overlap scan skips exact entries already present
  in the authoritative ledger; and wrapper-owned Coinbase REST reads share one
  adapter-owned, thread-safe HTTP-429 cooldown and bounded recovery probe.
- Approval: after the runtime was stopped and read-only database, log, source,
  SDK, and graph evidence established the exact failure paths, the operator
  directed continuation of this combined safety patch on 2026-12-01 and
  confirmed the exposed API credential had been replaced.
- Completed implementation surface: the canonical execution-observation merge,
  exact fill-ledger lookup capability, account-fill scheduling, the existing
  Coinbase REST adapter's read-only call path, regression coverage, living
  documentation, repository-graph reconciliation, complete local validation,
  and one task-ending commit.
- Preserved boundaries and non-goals: keep `client_order_id` as internal order
  identity and exchange `order_id`/`entry_id` only at exchange-facing and exact
  fill-idempotency boundaries; do not relax the positive-price constraint, add
  a second reconciliation path, automatically retry exchange mutations, change
  order economics or terminal-effect policy, mutate production data, contact
  Coinbase, start/restart/deploy the runtime, edit `products.json`, push Git
  history, or expand the operator-console roadmap.
- Baseline and user state: `prod` at `910d964d`; the runtime is stopped and the
  pre-existing runtime-generated `products.json` modification remains unstaged
  and must stay untouched.
- Accepted limitation: a price-less external order is now persisted safely, but
  the existing exact reconciler still supports owned base-sized limit orders
  only and fails closed until positive limit-price evidence exists; market-order
  exact semantics remain a separately approved design problem.
- Completion evidence: `./scripts/run_tests.sh` passes 2,179 tests with 17
  skipped and 11 external tests deselected. The repository graph rebuild records
  410 files, 12,042 symbols, 1,745 indexed tests, and 222 semantic records with
  no parse findings, fatal errors, or history-snapshot errors. Source compilation
  and diff-integrity checks pass. No runtime, deployment, production-database
  mutation, exchange call, or `products.json` edit was performed.
- Next gate: after review of this task-ending commit, the operator may separately
  authorize the supported paused deployment/restart and observe private-feed,
  reconciliation, and REST-rate-limit health before resuming trading.

- Workflow stage: `COMPLETE` for Unified Operator Console Stage 4.
- Completed implementation objective: add one review-before-submit strategy composer for a single
  managed limit order or deterministic span inside the unified TypeScript
  console, backed by shared server-side creation-policy validation and the
  canonical Python span planner.
- Approval: the operator explicitly approved the reviewed Stage 4
  implementation boundary on 2026-12-01.
- Approved behavior and scope: reject unknown or malformed reveal conditions,
  sizing strategies, and creation policies before persistence; expose one typed
  read-only `v1.stealth.plan_span` method through the existing application and
  operator-protocol boundaries; add Single and Span composer workflows with
  immutable reviewed payloads and review-bound `client_order_id`/`span_id`
  values; expose price, time-delay, and spread conditions plus fixed sizing and
  validated single-order tranche sizing; retain existing reveal-pricing,
  follow-up, target, replacement, anchor-repricing, hotpoint, and notes inputs;
  distinguish not-sent, definitive rejection, partial/success, and unknown
  command outcomes without automatic replay; add focused Python, TypeScript,
  DOM, protocol, schema, and interaction coverage; reconcile living
  documentation and the repository graph; run complete local validation; and
  create one task-ending commit.
- Completed implementation surface: creation-policy business validation,
  canonical span planning, `ExecutionCore`/bridge query capability, operator
  method enums and JSON-RPC dispatch, executable schema/generated TypeScript
  declarations/API reference, console session/state/composer/view/styles/tests,
  exact-pinned frontend test dependencies and lockfile, living documentation,
  and repository-graph/tracking evidence.
- Accepted risks and deferred faults: single-order review presents requested
  values and labels server normalization rather than introducing a second pure
  single-order planner; valid legacy cumulative-volume, product-ratio,
  composite, and adaptive-sizing contracts remain outside the new composer
  until their runtime market-data semantics receive separate review; malformed
  legacy requests may now fail visibly instead of creating unusable durable
  state.
- Explicit non-goals: no Stage 5 intervention, recovery, import/export, runtime
  control, or audit workflow; no Stage 6 cutover or modernization/deletion of
  either prototype HTML client; no new order type or strategy economics; no
  database schema/data mutation, exchange activity, authentication or remote
  exposure, deployment execution, runtime start/restart, `products.json`, Git
  push, or automatic command replay.
- Baseline and preserved user state: `prod` at `d31ca834`; the pre-existing
  runtime-generated `products.json` modification remains unstaged and must stay
  untouched. The runtime is stopped, so live operator/exchange integration is
  not claimed by this stage.
- Completion evidence: the exact pinned frontend gate passes locked install,
  deterministic protocol-declaration verification, strict ESLint, strict
  TypeScript, all 24 Vitest cases across five files, production build, and
  static-asset verification. The complete local non-external Python gate passes
  2,174 tests with 17 skipped and 11 external tests deselected. The mandatory
  regression-only gate separately passes 1,319 tests with 17 skipped. The
  repository graph records 410 files, 12,021 symbols, 1,740 indexed tests, and
  222 semantic records with no parse findings, fatal errors, history-snapshot
  errors, stale reviewed evidence, or mismatches. No runtime, deployment,
  production-database mutation, or exchange integration was run.
- Next gate: Stage 5 trading controls and intervention/recovery workflows remain
  separately scoped. Modernizing or deleting `ui_order_span_builder.html`
  remains deferred until validated parity and the Stage 6 cutover decision.
- Workflow stage: `COMPLETE` for Unified Operator Console Stage 3 only.
- Completed implementation objective: replace the Stage 2B placeholder with one
  read-only console runtime that bootstraps through the existing typed
  JSON-RPC contract and presents connection state, runtime health, active
  parent/child strategy navigation, execution evidence, and bounded live
  projection updates.
- Approval: the operator explicitly approved Stage 3 on 2026-12-01 after the
  Stage 2B closeout identified it as the next implementation boundary.
- Approved scope: one browser-owned WebSocket session and request correlator;
  bootstrap-gated projection state; visible connection/bootstrap/stale/error
  states; read-only runtime and lifecycle-delivery health; active strategy tree
  and selected-strategy execution evidence; bounded latest-per-product market
  observations and bounded presentation histories; responsive accessible
  navigation; focused TypeScript tests; living documentation, repository-graph
  reconciliation, complete local validation, and one task-ending commit.
- Explicit non-goals: no Stage 4 strategy composer; no Stage 5 runtime or order
  interventions, recovery, import/export, or mutation controls; no Stage 6
  cutover or deletion/modification of the two supported prototype HTML clients;
  no protocol, schema, Python backend, exchange, order, lifecycle, database,
  data, authentication, remote-exposure, deployment, runtime-start/restart,
  `products.json`, Git-push, or automatic command-replay change.
- Baseline and preserved user state: `prod` at `d5223374`; the pre-existing
  runtime-generated `products.json` modification remains unstaged and
  untouched. The runtime is stopped, so validation used deterministic
  frontend tests/build plus the complete local non-external suite rather than
  claiming a live operator-session integration.
- Completion evidence: the exact pinned Node.js 26.14.0/npm 11.21.3 frontend
  gate passes locked install, deterministic protocol-declaration verification,
  strict ESLint, strict TypeScript, all 11 Vitest cases across three files,
  production build, and asset verification. The complete local non-external
  Python gate passes 2,148 tests with 17 skipped and 11 external tests
  deselected. Repository-graph rebuild/check and final diff integrity pass.
  No runtime, deployment, database mutation, or exchange integration was run;
  live browser integration remains intentionally unclaimed while the runtime
  is stopped.
- Next gate: Stage 4 strategy composition remains separately scoped and
  requires focused current-checkout review plus explicit operator approval.
- Workflow stage: `COMPLETE` for Unified Operator Console Stage 2B only.
- Completed implementation objective: add the pinned Node/npm and locked
  TypeScript/Vite build foundation, deterministic JSON Schema-to-TypeScript
  generation, one canonical frontend bootstrap/validation path, and production
  built-asset delivery through the existing operator listener before later
  console workflows are implemented.
- Approval: after the Stage 2B boundary was reviewed against the accepted
  `design_specs/OPERATOR_CONSOLE.md`, the operator explicitly approved Stage 2B
  implementation on 2026-12-01.
- Approved scope: tracked frontend source/configuration/generated protocol
  declarations and npm lockfile; strict lint/typecheck/unit/build gates; pinned
  Linux Node/npm prerequisites; `setup.sh`, release, and deployment reuse of one
  frontend script; an explicit static-asset adapter composed by `main.py` and
  served on the existing operator listener; static-health/deployment regression
  coverage; living documentation, repository-graph reconciliation, complete
  local validation, and one task-ending commit.
- Explicit non-goals: no Stage 3-6 projection, navigation, strategy-composer,
  intervention, recovery, import/export, or cutover behavior; no deletion or
  modification of the two supported prototype HTML clients; no operator wire,
  order, exchange, lifecycle, database/schema/data, authentication, remote
  exposure, deployment execution, runtime restart, `products.json`, or Git-push
  change. Reproducible `dist/` and installed Node dependencies remain ignored
  build artifacts.
- Baseline and preserved user state: `prod` at `c9009da2`; the pre-existing
  runtime-generated `products.json` modification remains unstaged and untouched.
- Completion evidence: the exact pinned Node/npm frontend gate passes its
  locked clean install, deterministic generated-declaration check, lint, strict
  typecheck, Vitest run, Vite production build, and production-asset verifier.
  The complete local non-external Python gate passes 2,148 tests with 17
  skipped and 11 external tests deselected. Changed-Python compilation, shell
  syntax checks, and the repository-graph build pass. The graph records 398
  files, 11,296 symbols, 1,728 indexed tests, and 222 semantic records with no
  parse findings, fatal errors, or history-snapshot errors.
- Workflow stage: `COMPLETE` for the approved authenticated-order revision,
  reconnect-containment, Coinbase SDK logging, and scoped data-repair objective.
- Completed implementation objective: preserve immutable original strategy
  intent while accepting only REST-verified Coinbase order size/price revisions
  for externally created placements; contain repeated private-feed recovery
  instead of clean-close reconnect thrashing; emit each SDK WebSocket log record
  once; and repair the two audited malformed stealth reveal-history rows.
- Approval: after read-only live WebSocket, REST, database, persistence, and
  reconciliation evidence identified one accepted external size edit and two
  exact malformed history rows, the operator explicitly approved the proposed
  implementation, complete local validation, and guarded live-data mutation on
  2026-12-01.
- Implemented contract: `order_parent` and `intended_size` retain original
  strategy intent, while current venue size/price and revision evidence are
  separately durable. Only an external order with matching Coinbase REST edit
  history may advance those terms; internally owned or unverified changes fail
  closed. Private-feed recovery uses bounded exponential delay and a pause
  circuit, and the SDK child logger no longer duplicates root-owned records.
- Live repair evidence: while the runtime remained stopped, the production
  schema gained the three venue-term columns and immutable revision-audit table.
  Exact reconciliation preserved original intent `10 @ 3700` for
  `99c9f81f-8ab1-4993-bcdb-300428720de1`. Coinbase had received a newer external
  edit after the initially audited size-5 edit; fresh REST and local state now
  agree on OPEN, zero fills, accepted `1 @ 3700`, revision 1, with no retry or
  quarantine. Both accepted edits remain in Coinbase history and the latest
  accepted edit is the recorded current revision.
- Scoped history repair: one guarded transaction converted the sole string item
  in each `revealed_orders` array for stealth orders
  `5bade211-ae41-422a-96c3-a19d31eba3e3` and
  `685552b6-dc8e-412e-a7c7-77392229c5bc` into the matching 22-key JSON object.
  Exact raw hashes, strict syntax whitelisting, reveal-history evidence, and
  accepted placement-attempt evidence were revalidated under row locks before
  either compare-and-set update committed.
- Completion evidence: the complete local non-external gate passes 2,140 tests
  with 17 skipped and 11 external tests deselected. Changed-Python compilation,
  `git diff --check`, and repository-graph build/check pass. The graph records
  378 files, 9,273 symbols, 1,721 indexed tests, and 222 semantic records with no
  parse findings, fatal errors, history-snapshot errors, or mismatches.
- Explicit non-goals: no exchange placement, edit, or cancellation; no runtime
  restart or deployment/reset operation; no mutation of original strategy
  intent; no automatic adoption of internally owned modifications; no broad
  historical rewrite; no `products.json` change; and no Git push.
- Baseline and preserved user state: `prod` at `fadfa1ca`; the pre-existing
  runtime-generated `products.json` modification remains unstaged and untouched.
- Workflow stage: `COMPLETE` for the approved stealth reveal-history
  serialization and hydration-boundary correction only.
- Completed implementation objective: preserve every accepted reveal event as
  a JSON object across later canonical stealth lifecycle commits, and reject
  malformed non-object reveal-history entries during hydration instead of
  silently losing placement ownership.
- Approval: after a focused producer, persistence, hydration, bootstrap,
  live-data, test, documentation, and repository-graph review, the operator
  approved prevention, boundary validation, regression coverage, living
  documentation, graph reconciliation, and one task-ending commit on
  2026-11-30.
- Implemented contract: the shared database JSON encoder normalizes immutable
  `Mapping` values to ordinary dictionaries before recursively encoding nested
  timestamps and decimals. Startup and lazy hydration use one dedicated
  reveal-history parser that accepts only a JSON array of object entries;
  malformed rows are not cached or indexed, and batch hydration remains
  incomplete so startup fails closed.
- Completed scope: normalize immutable `Mapping` values through the existing
  database JSON encoder; enforce object-valued `revealed_orders` entries at
  the hydration boundary; cover accepted-placement history followed by later
  lifecycle persistence and malformed-row rejection; reconcile the durable
  lifecycle design spec and repository graph; run the complete local gate.
- Explicit non-goals: no live-database repair or other mutation, runtime
  restart, deployment/reset operation, Coinbase activity, lifecycle-state or
  root/child behavior change, operator-protocol weakening, WebSocket reconnect
  change, SDK logging cleanup, `products.json` change, Git push, or general
  repair command. The currently malformed live rows require a separately
  reviewed read-only repair report and explicit data-mutation approval.
- Completion evidence: the PostgreSQL regression proves an accepted reveal
  event containing a timestamp remains a JSON object after the later terminal
  execution transaction; startup and lazy hydration regressions reject scalar
  history entries without building placement ownership. The complete local
  non-external gate passes 2,127 tests with 17 skipped and 11 external tests
  deselected. Changed-Python compilation, `git diff --check`, and repository-
  graph build/check pass. The graph records 378 files, 9,243 symbols, 1,708
  indexed tests, and 222 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or mismatches.
- Baseline and preserved user state: `prod` at `6b4bbaf0`; the pre-existing
  runtime-generated `products.json` change remains unstaged and untouched.
- Workflow stage: `COMPLETE` for the approved authenticated user-feed
  desynchronization diagnostic only.
- Completed implementation objective: retain the first desynchronization cause
  for each private-feed generation after the automatic fresh-snapshot recovery,
  so the next clean application-initiated reconnect can be attributed without
  relying on the bounded operator log ring.
- Approval: after live logs and database observations proved three successful
  private-feed generation recoveries but no retained cause, the operator
  approved the observability-first change on 2026-11-30.
- Implemented contract: `UserFeedProcessor` records one current-process
  desynchronization count and one sticky last incident before optional log
  emission. The incident contains UTC observation time, generation, reason,
  and explicitly allowlisted, length-bounded details; authenticated raw payloads
  cannot enter it. A successful next generation does not erase the incident,
  and `engine_status.user_feed` exposes both fields through the existing status
  path.
- Explicit non-goals: no sequence, validation, reconnect, backoff, snapshot,
  lifecycle, reconciliation, Coinbase subscription, database/schema,
  deployment, UI, process-control, SDK logging, live-runtime restart, or
  `products.json` behavior change. The diagnostic resets on process restart and
  is not durable execution evidence.
- Completion evidence: 149 focused authenticated-feed/startup regressions pass.
  The complete local non-external gate passes 2,125 tests with 17 skipped and
  11 external tests deselected. `git diff --check` and repository-graph
  build/check pass. The graph records 378 files, 9,241 symbols, 1,707 indexed
  tests, and 221 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or mismatches.
- Baseline and preserved user state: `prod` at `91b35fa5`; the pre-existing
  runtime-generated `products.json` change remains unstaged and untouched.
- Workflow stage: `COMPLETE` for the approved `market_tick` fresh-start
  warm-load correction only.
- Completed implementation objective: make the first history read enter the
  existing locked lazy-storage preparation path before querying, so a fresh
  runtime database cannot race the recorder's asynchronous retention worker
  and emit `UndefinedTable` while metrics hydration starts empty.
- Approval: after live database inspection proved that the table was created
  moments after the failed warm read, the operator approved the focused fix on
  2026-11-30.
- Implemented contract: insert, retention, and history-read operations now
  enter one adapter-owned `_storage_lock` preparation path. Preparation still
  uses its independent connection, history replay still uses a separate
  independent connection, failures remain best effort and retryable, and
  `market_tick` remains optional lazy telemetry outside canonical bootstrap.
- Completed scope: the existing market-data persistence adapter, absent-table
  and concurrent first-read/retention regression coverage, task-relevant
  documentation and repository-graph evidence, the complete validation gate,
  and one task-ending commit.
- Explicit non-goals: no canonical bootstrap or required-table change,
  deployment/reset/setup behavior change, recorder queue/retention policy,
  metrics replay retry, trading or Coinbase behavior, reconciliation warning
  wording, SDK logging configuration, external-order adoption semantics,
  `products.json` refresh handling, live database mutation, Git push, or any
  other observed startup cleanup.
- Completion evidence: all 19 focused market-tick regressions pass. The
  complete local non-external gate passes 2,123 tests with 17 skipped and 11
  external tests deselected. `git diff --check` and repository-graph
  build/check pass. The graph records 378 files, 9,234 symbols, 1,705 indexed
  tests, and 221 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or mismatches.
- Baseline and preserved user state: `prod` at `5dfa45c9`; the pre-existing
  runtime-generated `products.json` key-order change belongs to the operator
  environment and must remain unstaged and untouched by this task.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.4 process-boundary reassessment and architecture closeout only.
- Completed documentation objective: record the reviewed decision to retain
  one modular-monolith runtime process because no candidate currently has both
  a justified operational need and the complete cross-process failure,
  replay, health, supervision, and security contracts required for safe
  extraction.
- Approval: after a focused review of composition, startup/shutdown,
  transactional lifecycle delivery, public market-data callbacks, operator
  command replay semantics, reconciliation routing, deployment ownership,
  database concurrency, tests, documentation, and repository-graph evidence,
  the operator explicitly approved the Stage 9.4 documentation closeout on
  2026-11-30.
- Completed scope: one durable process-boundary reassessment design spec;
  living architecture, dependency, checklist, and design-index reconciliation;
  correction of the obsolete synchronous lifecycle-audit statement;
  repository-graph evidence; the complete local validation gate; and one
  task-ending commit.
- Explicit non-goals: no process or service extraction, new entrypoint,
  broker, IPC or network protocol, database/schema/data change, dedicated
  database connection, runtime/deployment/bootstrap/reset behavior change,
  authentication, CLI/UI implementation, operator method change, delivered-
  outbox purge, secondary reveal-history durability, Coinbase activity, live
  database mutation, or Git push.
- Accepted decision: the lifecycle dispatcher is the first future extraction
  candidate because its PostgreSQL lease and idempotent projection boundary is
  durable, but its startup proof, worker liveness, requeue wake-up, deployment
  supervision, and multi-process locking contract are not independent today.
  Public market data, the operator gateway, reconciliation, strategy
  evaluation, authenticated ingestion, and authoritative order lifecycle are
  less ready. Reconsider extraction only for measured contention, delivery
  lag, resource pressure, an independent availability or trust requirement,
  or justified independent scaling/release cadence.
- Completion evidence: the design spec, living architecture, dependency
  contract, checklist, stale lifecycle statement, design index, and repository
  graph are reconciled without runtime changes. The complete local
  non-external gate passes 2,121 tests with 17 skipped and 11 external tests
  deselected. `git diff --check` and repository-graph build/check pass. The
  graph records 378 files, 9,217 symbols, 1,703 indexed tests, and 221 semantic
  records with no parse findings, fatal errors, history-snapshot errors, or
  mismatches.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.3A only.
- Completed implementation objective: preserve delivered lifecycle history and
  eligible snapshots through ordinary guarded stealth cleanup without changing
  producer, dispatcher, canonical-state, or reset behavior.
- Approval: after a focused schema, cleanup-lock, projection, audit-reader,
  operator, deployment, test, documentation, and dependency review, the
  operator explicitly approved the Stage 9.3A implementation plan on
  2026-11-30.
- Implemented contract: canonical bootstrap removes the two legacy lifecycle
  projection cascade constraints; cleanup retains lifecycle outbox, history,
  snapshots, event stream, placement attempts, and stealth moves; the read-only
  audit resolves archived logical IDs through flat execution ownership and
  accepts a missing canonical row only when its highest durable outbox status
  is terminal. Missing nonterminal owners still fail closed.
- Explicit non-goals: no delivered-outbox purge or retention interval,
  permanent deduplication ledger, historical backfill, general repair command,
  new UI/API/CLI audit workflow, producer/delivery change, process split,
  Coinbase activity, live database mutation outside the test harness, reset
  execution, deployment, Git push, or secondary reveal-history durability.
- Completion evidence: legacy constraint migration, retained projection
  cleanup, secondary reveal-history cascade, archived audit discovery, and
  nonterminal fail-closed behavior are covered. The complete local
  non-external gate passes 2,121 tests with 17 skipped and 11 external tests
  deselected. Changed-Python compilation, tool-manifest JSON validation, and
  `git diff --check` pass. The repository graph records 377 files, 9,190
  symbols, 1,703 indexed tests, and 220 semantic records with no parse
  findings, fatal errors, history-snapshot errors, or mismatches.
- Separate observed debt: `check_fill_parents.py` queries a nonexistent
  `parent_order_id` column from `stealth_order_snapshots`; it remains outside
  Stage 9.3A and must not be treated as a supported audit reader.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.2C only.
- Completed implementation objective: cut every stealth lifecycle producer over
  from the synchronous fail-soft registry to caller-owned transactions that
  commit canonical state and immutable outbox evidence together, then remove
  the synchronous producer path.
- Approval: after a focused review of all lifecycle producers, placement and
  recovery transactions, restart hydration, fill/cancellation ordering,
  projection payloads, audit tooling, tests, documentation, and dependency
  blast radius, the operator explicitly approved the Stage 9.2C implementation
  plan on 2026-11-30.
- Approved behavior: preserve committed `TRIGGERED` state across restart;
  durably reset interrupted `PENDING` holds; durably contain invalid hydrated
  active orders; prepare one `REVEAL_ATTEMPTED` occurrence before every REST
  placement; record live, move, and recovered acceptance; deduplicate repeated
  placement blocks against canonical failure state; treat local cancellation
  as the logical lifecycle boundary; emit fill evidence only for a positive
  cumulative advance and before any same-transaction terminal transition; and
  carry complete event-time state in each immutable transition.
- Approved scope: operation-specific caller-owned transaction primitives;
  creation, condition, hydration, placement, execution, cancellation, rearm,
  and containment producer cutover; expected-state and event-identity replay
  guards; synchronous lifecycle-registry and legacy writer removal; durable
  audit-tool classification; complete local tests, living documentation,
  repository graph, and one task-ending commit.
- Explicit non-goals: no lifecycle retention or delivered-row purge policy,
  historical backfill, reveal-history authority change, process split, broker,
  UI/API/CLI or operator-protocol change, Coinbase request-shape change,
  deployment, reset execution, live database mutation outside the test
  harness, Coinbase activity, Git push, Stage 9.3+, Stage 3F, negative-maker
  behavior, or future CLI work.
- Accepted failure contract: a failed pre-REST state/outbox transaction makes
  no REST request; ambiguous post-acceptance persistence pauses for existing
  recovery and never resubmits; a failed local/unconfirmed producer transaction
  publishes no in-memory success; confirmed exchange acceptance remains indexed
  in memory for attribution while the runtime pauses and durable recovery stays
  authoritative; and a post-commit projection failure changes no trading state
  and remains isolated to the existing delivery retry or quarantine lane.
- Completion evidence: every approved producer uses operation-specific atomic
  persistence, contract-version-3 rows carry complete event-time context, the
  synchronous registry and legacy lifecycle writers are removed, and the audit
  tool distinguishes durable lifecycle projections from secondary reveal
  history. The complete local non-external gate passes 2,118 tests with 17
  skipped and 11 external tests deselected. Changed-Python compilation,
  tool-manifest JSON validation, and `git diff --check` pass. The graph check
  records 377 files, 9,182 symbols, 1,700 indexed tests, and 220 semantic
  records with zero parse findings, fatal errors, history-snapshot errors, or
  mismatches.
- Post-completion documentation reconciliation: stale pre-cutover descriptions
  in deployment, architecture, module, schema, and persistence commentary were
  corrected after the operator accepted Stage 9.2C. No runtime behavior changed.
- Stage 9.3 design decision: operator cleanup must preserve durable lifecycle
  audit history. The current cleanup retains the lifecycle outbox but still
  cascade-deletes lifecycle-history and snapshot projections; retention-schema
  implementation and any delivered-row purge remain separately gated.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.2D only.
- Completed implementation objective: make the lifecycle outbox safely
  deliverable before any Stage 9.2C producer cutover by adding bounded leased
  delivery, retry/quarantine and exact requeue, idempotent atomic projections,
  operator health, and the minimum pending-outbox cleanup guard.
- Approval: after a renewed producer, transaction, projection, cleanup,
  startup/shutdown, operator, deployment, test, documentation, and graph
  review, the operator approved the Stage 9.2D implementation plan on
  2026-11-30.
- Approved scope: forward-compatible lifecycle contract/schema expansion;
  delivery-only persistence capability; one in-process bounded dispatcher;
  per-logical-`client_order_id` ordering; atomic projection plus acknowledgement;
  retry, lease recovery, quarantine, and exact operator requeue; runtime health
  projection; cleanup blocking while evidence is undelivered; canonical
  bootstrap/reset/deployment reconciliation; full tests, living documentation,
  repository graph, and one task-ending commit.
- Explicit non-goals: no lifecycle producer or canonical-state write to the
  outbox, synchronous lifecycle-hook removal, placement/fill/WebSocket hook
  change, `REVEAL_ATTEMPTED` producer, lifecycle producer repair, Stage 9.2C,
  retention/purge policy, process split, new broker, Coinbase activity, live
  database mutation outside the test harness, reset execution, deployment,
  Git push, Stage 3F, negative-maker behavior, or future general CLI work.
- Accepted failure contract: an outbox projection failure never mutates
  canonical trading state or pauses trading; it retries and can quarantine only
  that logical delivery lane. Cleanup refuses to remove stealth rows while any
  lifecycle evidence is not delivered. Owned delivery operations update only
  delivery metadata, never transition payload columns.
- Completion evidence: the delivery-only worker, persistence ports and adapter,
  schema migration, atomic idempotent projections, lease/retry/quarantine and
  exact requeue, cleanup guard, operator/deployment health, reset/bootstrap
  descriptions, living documentation, and repository graph are reconciled.
  The complete local non-external gate passes 2,127 tests with 17 skipped and
  11 external tests deselected. Changed-Python compilation, JSON validation,
  and `git diff --check` pass. The graph check records 379 files, 9,210
  symbols, 1,707 indexed tests, and 220 semantic records with zero parse
  findings, fatal errors, history-snapshot errors, or mismatches.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.2B only.
- Completed implementation objective: add the inactive durable lifecycle-outbox
  foundation and immutable transition contract without changing runtime
  lifecycle production, delivery, projection, or operator behavior.
- Approval: after a focused lifecycle-producer, transaction, projection,
  retention, deployment, test, documentation, and repository-graph review, the
  operator explicitly approved Stage 9.2B implementation on 2026-11-30.
- Approved scope: one enum-backed immutable lifecycle-transition model; one
  non-cascading `stealth_lifecycle_outbox` table with versioned payload,
  internal `client_order_id` identities, explicit status direction, stable
  event identity, and per-client ordering evidence; one cursor-owned internal
  insert primitive with no auto-committing public append path; canonical
  schema/bootstrap/reset reconciliation; tests; living documentation;
  repository graph; and one task-ending commit.
- Explicit non-goals: no producer cutover, runtime outbox write, dispatcher,
  delivery status/lease/retry/quarantine field, projection idempotency change,
  lifecycle-hook removal, new lifecycle emission, `REVEAL_ATTEMPTED` behavior,
  pre-reveal cancellation repair, guarded-cleanup behavior change, UI/API/CLI
  or protocol change, process split, deployment, reset execution, production
  database mutation, Coinbase activity, Git push, Stage 9.2C+, Stage 3F,
  negative-maker behavior, or future CLI work.
- Accepted staging constraint: Stage 9.2B provides no runtime durability by
  itself. Stage 9.2C cannot ship without Stage 9.2D delivery and the minimum
  pending-outbox cleanup guard; that later operational cutover remains
  separately gated and unapproved.
- Completion evidence: the immutable transition model, cursor-owned insertion,
  non-cascading required table, bootstrap/reset reconciliation, unit and
  database-backed regression coverage, living documentation, design spec, and
  repository graph are reconciled. The complete local non-external gate passed
  2,115 tests with 17 skipped and 11 external tests deselected. Changed-Python
  compilation and `git diff --check` pass. The graph check records 377 files,
  9,062 symbols, 1,699 indexed tests, and 215 semantic records with zero parse
  findings, fatal errors, history-snapshot errors, or mismatches.
- Workflow stage: `COMPLETE` for modular-monolith checklist item 9,
  Stage 9.2A only.
- Completed implementation objective: make every stealth exchange-placement
  attempt durably identifiable before REST submission, reject placement when
  its local parent/attempt transaction cannot commit, persist classified
  accepted/rejected/indeterminate/aborted outcomes, and recover unresolved
  attempts from complete authenticated order-history evidence without blind
  resubmission.
- Approval: after the focused lifecycle producer, placement, schema,
  reconciliation, retention, deployment, test, and dependency review, the
  operator explicitly approved implementation of Stage 9.2A only on
  2026-11-30.
- Approved scope: one canonical `stealth_placement_attempts` journal; enum- and
  model-backed attempt identity/state; atomic placement-parent plus prepared-
  attempt admission for ordinary reveal, post-only retry, and revealed move;
  strict outcome persistence; startup recovery using fully paginated Coinbase
  order evidence; fail-closed pause/quarantine on absent, incomplete, or
  contradictory evidence; canonical schema/bootstrap/reset/deployment
  reconciliation; full tests; living documentation; repository graph; and one
  task-ending commit.
- Explicit non-goals: no lifecycle outbox table or dispatcher, lifecycle-hook
  cutover, lifecycle projection/FK retention change, new lifecycle event,
  best-effort placement/fill/WebSocket hook change, manual requeue command,
  operator protocol/UI change, process split, deployment, reset execution,
  live database mutation outside the test harness, Coinbase activity, Git
  push, Stage 9.2B+, Stage 3F, negative-maker behavior, or future CLI work.
- Accepted failure contract: a prepared attempt is treated as potentially sent
  after a crash; recovery never resubmits it. Complete matching exchange
  evidence may finalize acceptance. Missing, incomplete, duplicate, or
  contradictory evidence retains/quarantines the attempt and prevents strategy
  activation rather than inventing rejection or acceptance.
- Validation: the complete local non-external gate passes 2,100 tests with 17
  skipped and 11 external tests deselected. Changed-Python compilation,
  `git diff --check`, living-document reconciliation, and repository-graph
  build/check pass. The graph reports 376 files, 9,040 symbols, 1,693 indexed
  tests, and 213 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or check mismatches.
- Superseded boundary note: Stages 9.2B, 9.2D, 9.2C, and 9.3A were later
  approved and completed as recorded above. Delivered-row purge and permanent
  event-identity deduplication remain deferred. The Stage 9.4 no-split
  reassessment and architecture closeout is complete as recorded above.
- Workflow stage: `COMPLETE` for Market-Data Consistency Checklist item 4.
- Completed implementation objective: prevent a finite crossed public quote (`best_bid >
  best_ask`) from becoming a negative spread, satisfying a maximum-spread
  reveal condition, or reaching quote-dependent strategy, presentation,
  telemetry, anchor, or audit consumers as usable market evidence.
- Approval: after a focused ingress, condition, reveal-pricing, anchor,
  projection, telemetry, lifecycle-audit, compatibility, UI-freshness, test,
  documentation, and repository-graph review, the operator explicitly approved
  implementation on 2026-11-30.
- Approved behavior: preserve raw event identity and valid product, price, and
  volume evidence; treat a positive finite crossed pair as one unusable quote
  by replacing both fields with the established `0.0` sentinel; retain locked
  quotes where bid equals ask; reset only spread continuity; and retain the
  established configured-limit/last-trade fallback for quote-dependent reveal
  and anchor pricing.
- Approved scope: one shared quote-coherence helper; enum-backed crossed-quote
  diagnostics; public numeric admission; retained bridge/evaluator and derived-
  spread defenses; process-local health; focused cases run through the complete
  non-external gate; living documentation; repository-graph reconciliation;
  and one task-ending commit.
- Explicit non-goals: no whole-ticker rejection, quote swapping or clamping,
  new continuity boundary, reconnect/retry, structural-admission, product-
  routing, price-versus-book coherence, quote-size admission, order/fill
  identity, database schema or data migration, operator protocol/UI change,
  cross-venue aggregation change, deployment, reset, Coinbase activity,
  Stage 3F, modular-monolith item 9, future CLI work, or Git push.
- Accepted deferral: the retained UI has no age/staleness indicator for its
  last spread sample. That existing presentation fault applies to every
  unavailable quote and remains separately gated rather than being bundled
  into quote admission.
- Validation: the complete local non-external gate passes 2,080 tests with 17
  skipped and 11 external tests deselected. Changed-Python compilation,
  `git diff --check`, living-document reconciliation, and repository-graph
  build/check pass. The graph reports 373 files, 8,946 symbols, 1,680 indexed
  tests, and 210 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or check mismatches.
- Workflow stage: `COMPLETE` for Market-Data Consistency Checklist item 3.
- Completed implementation objective: admit public ticker envelope/event/row structure before
  the sole ticker worker so malformed Coinbase JSON cannot terminate that
  worker, leak an empty or unconfigured product identity into consumers, or
  falsely advance aggregate feed continuity.
- Approval: after the focused producer/consumer, redundant-replica
  correlation, bounded-queue, worker-lifecycle, product-attribution,
  continuous-condition, health, test, documentation, and repository-graph
  review, the operator explicitly approved implementation on 2026-11-30.
- Approved behavior: retain raw occurrence identity for correlation; admit
  only dictionary ticker events with list containers and dictionary rows whose
  product IDs exactly match configured public sources; preserve valid siblings
  in order; carry unattributable structure through one typed unknown-count,
  all-configured-product continuity boundary before surviving rows; use a
  control-only empty-ticker carrier when no row survives; and exclude
  structurally unusable ticker envelopes from aggregate liveness evidence.
- Approved scope: public ticker ingress and correlator typing; enum-backed
  structure diagnostics and continuity cause; existing boundary/bridge reason
  projection; worker-survival, ordering, correlation, queue-recovery,
  liveness, and diagnostic tests; living documentation; repository-graph
  reconciliation; complete local validation; and one task-ending commit.
- Explicit non-goals: no broad worker exception suppression, public reconnect
  or retry change, private-feed change, numeric-admission change, crossed-quote
  policy, product-routing/configuration change, database/schema/data mutation,
  order/fill identity change, UI/API/CLI/protocol change, deployment,
  bootstrap, reset, Coinbase activity, Stage 3F, modular-monolith item 9,
  future CLI work, or Git push.
- Accepted risk/deferral: structurally valid empty event/ticker lists remain
  no-op evidence because the checkout has no authoritative contract proving
  they are invalid. Unexpected downstream strategy, projection, telemetry,
  persistence, and anchor failures remain loud rather than being converted
  into structural recovery. At that checkpoint, finite crossed quotes remained
  checklist item 4.
- Validation: the complete local non-external gate passes 2,066 tests with 17
  skipped and 11 external tests deselected. Changed-Python compilation,
  `git diff --check`, living-document reconciliation, and repository-graph
  build/check pass. The graph reports 373 files, 8,929 symbols, 1,671 indexed
  tests, and 209 semantic records with no parse findings, fatal errors,
  history-snapshot errors, or check mismatches.
- Remaining checklist at that checkpoint: finite crossed-quote policy was item
  4 and remained separately gated until its later approval.
- Workflow stage: `COMPLETE` for Market-Data Consistency Checklist item 1.
- Completed implementation objective: public market-source identity and exact
  execution-product identity now form one explicit, restart-stable routing
  contract.
  Configured `spot`/`derivatives` IDs remain exact execution instruments;
  `ticker_to_trading` directly maps an exceptional public source to one
  configured execution target; public and private subscriptions, product
  metadata, operator projections, telemetry, warm hydration, and lifecycle
  auditing must agree with that contract.
- Approval: after a focused configuration, startup catalog, public/private
  subscription, order creation, operator UI/protocol, telemetry schema,
  hydration, audit, candle-backfill, existing-data, failure, documentation,
  and graph review, the operator explicitly approved implementation on
  2026-11-30. The approved failure policy is fail closed: a configured
  execution target reported missing or trading-disabled aborts startup, and
  USD/USDC instruments are never silently substituted.
- Approved scope: configuration validation and persistence; split public-source
  and private-execution subscriptions; union metadata loading; target-keyed
  strategy and operator projections with additive source provenance; a
  configured USDC spot default; dual-identity `market_tick` storage and warm
  replay; lifecycle-audit correlation; candle-backfill default source scope;
  focused/full tests; living documentation; repository graph; and the required
  task-ending commit.
- Explicit non-goals: do not contact Coinbase, mutate a live database, deploy,
  reset data, infer instruments from suffixes, model CDE funding/collateral,
  silently fall back between USD and USDC, change order/fill identity, alter
  ticker structural admission or crossed-quote policy, begin Stage 3F or
  modular-monolith item 9, add the future CLI, or push Git history.
- Preserved boundaries: CDE instruments remain identity-routed and
  funding/collateral remains account state; order/fill identity, children,
  ticker ordering, public retry/continuity policy, deployment/bootstrap/reset,
  and Coinbase order requests are unchanged. Legacy `market_tick` rows remain
  source-keyed instead of being relabeled by current configuration.
- Validation: the complete local non-external gate passes 2,049 tests with 17
  skipped and 11 external tests deselected; the exact regression gate passes
  1,236 tests with 17 skipped. Focused routing coverage passes 212 tests.
  Changed-Python compilation, JSON parsing, tool-capability digest validation,
  and diff check pass. Repository-graph build reports 373 files, 8,896 symbols,
  1,658 indexed tests, and 208 semantic records with no parse findings, fatal
  errors, history-snapshot errors, or check mismatches.
- At that closeout, structural ticker-envelope admission and finite crossed-
  quote policy remained items 3 and 4, separately gated.
- Completed implementation objective: finite public-ticker numeric admission
  before the first per-ticker side effect. Price, bid, ask, and 24-hour volume
  are normalized independently; unusable present values become the established
  zero/unavailable sentinel while valid sibling evidence remains usable.
- Approval: after a focused ordered-effects, strategy-continuity, cache,
  anchor, projection, telemetry, metrics, adaptive-fee, diagnostics,
  compatibility, test, documentation, and graph review, the operator explicitly
  approved the implementation plan on 2026-11-30.
- Preserved boundaries: raw events remain authoritative for correlation,
  deduplication, and bounded queue recovery; sanitization adds no continuity
  cause or product-wide rejection. Ticker ordering, side-effect order,
  reconnect/retry behavior, persistence schema, deployment/reset, order
  identity, UI/API/protocol, and exchange behavior are unchanged.
- Accepted deferrals at that closeout: structural ticker-envelope faults, finite-but-crossed
  quotes, historical ticker-to-trading-product warm-load key consistency,
  Stage 3F, negative-maker/rebate production behavior, the future CLI, and
  modular-monolith checklist item 9 remain separately gated.
- Validation: the complete local non-external gate passes 2,036 tests with 17
  skipped and 11 external tests deselected; the exact regression gate passes
  1,224 tests with 17 skipped. Focused tests prove additive finite conversion,
  independent field sanitization, valid-sibling progress, worker survival,
  compatibility-snapshot protection, last-known-good fee volume, counters, and
  first-occurrence warnings. Changed-Python compilation and diff check pass.
  Repository-graph build/check reports 373 files, 8,844 symbols, 1,647 indexed
  tests, and 208 semantic records with no parse findings, fatal errors, or
  mismatches.
- Completed implementation objective: correct `market_tick` fixed-scale telemetry
  precision without expanding the trading-price contract. New telemetry stores
  unconstrained PostgreSQL numeric values; existing fixed-scale tables migrate
  conditionally through an independent telemetry connection; non-finite input
  cannot enter persisted or projected metrics.
- Approval: after a focused recorder, reader, migration, startup warm-load,
  lock/latency, deployment/reset, test, documentation, and graph review, the
  operator explicitly approved the implementation plan on 2026-11-30.
- Preserved boundaries: live market prices remain float-origin observations;
  ticker ordering and bounded submission remain unchanged; telemetry remains
  best effort; canonical runtime bootstrap, destructive reset, deployment,
  order identity, strategy/execution authority, UI/API/protocol, Coinbase I/O,
  and existing rounded history are not changed or reconstructed.
- Accepted deferrals: historical ticker-to-trading-product warm-load key
  consistency, Stage 3F, negative-maker/rebate production behavior, the future
  CLI, and modular-monolith checklist item 9 remain separately gated.
- Validation: the complete local non-external gate passes 2,018 tests with 17
  skipped and 11 external tests deselected. Fake and isolated-PostgreSQL cases
  prove finite admission, independent one-time preparation, incompatible-schema
  failure, conditional typmod removal, preservation of already-rounded history,
  and four-decimal forward storage. Changed-Python compilation and diff check
  pass. Repository-graph build/check reports 372 files, 8,824 symbols, 1,638
  indexed tests, and 207 semantic records with no parse findings, fatal errors,
  or mismatches.
- Completed implementation objective: Operator Toolbox Safety Stage 3E. The
  reset-owned authenticated candle backfill now has inert imports, finite and
  request-bounded completed-minute planning, exact product/DB/window scope
  disclosure before side effects, dry-run isolation, full-batch response
  validation, exact Decimal persistence, an explicit database-bound store,
  target-local DDL readiness, truthful structured incomplete status, and a
  reset wrapper that reports but does not promote optional-history failure.
- Approval: after focused caller, history, Coinbase endpoint, product scope,
  window/chunk, database target, schema precision, failure, test, deployment,
  reset, and blast-radius review, the operator explicitly approved Stage 3E on
  2026-11-30.
- Preserved boundaries: no trading runtime, order identity, UI/API/protocol,
  deployment, bootstrap, production REST-adapter behavior, required runtime
  schema, or reset-required-schema semantics change. The optional candle table
  still has no runtime reader. No operator tool, live database, Coinbase
  request, deployment, reset, or Git push is executed during implementation.
- Accepted deferral: `market_tick` has the same fixed two-decimal telemetry
  precision fault, but it is a live recorder and startup-metrics source. Its
  persistence/migration/latency blast radius requires a separate focused
  review rather than expansion of Stage 3E.
- Validation: the complete local non-external gate passes 2,010 tests with 17
  skipped and 11 external tests deselected. Twenty-seven fake/in-memory candle
  cases plus the static governance contract cover planning, validation,
  exact-decimal persistence, failure continuation, target-local DDL, and reset
  containment without external I/O. Changed-Python compilation and diff check
  pass. Repository-graph build/check reports 372 files, 8,791 symbols, 1,630
  indexed tests, and 207 semantic records with no parse findings, fatal errors,
  or mismatches.
- Completed implementation objective: Operator Toolbox Safety Stage 3D. The
  two authenticated fee diagnostics now have inert imports, explicit exchange
  targets, sanitized pre-client disclosure, public REST-adapter access,
  complete fail-closed fill pagination, exact decimal evidence, allowlisted
  output, and synchronous public FeeManager inspection without a background
  worker. Their manifest entries now declare enforced disclosure,
  authenticated read only, empty debt, no caller, and no execution authority.
- Approval: after focused source, caller, SDK, endpoint-contract, output,
  pagination, arithmetic, failure, and blast-radius review, the operator
  explicitly approved the Stage 3D implementation plan on 2026-11-30.
- Explicit non-goals: do not execute either fee diagnostic, contact Coinbase,
  change production REST-adapter or FeeManager behavior, accept a
  `client_order_id` as an exchange lookup key, change database/schema/data,
  change UI/API/protocol/deployment/bootstrap/reset/candle behavior, add the
  future CLI, begin Stage 3E/3F, push Git history, or begin
  modular-monolith checklist item 9.
- Validation: the complete local non-external gate passes 1,982 tests with 17
  skipped and 11 external tests deselected. Twelve fake-client cases and the
  static governance suite prove the Stage 3D contract without executing either
  diagnostic or contacting Coinbase. Changed-Python compilation and diff check
  pass. Repository-graph build/check reports 371 files, 8,717 symbols, 1,611
  indexed tests, and 207 semantic records with no parse findings, fatal errors,
  or mismatches.
- Preserved boundaries: production REST/FeeManager behavior, runtime, schema,
  data, UI, API, protocol, deployment, bootstrap, reset, candle backfill, and
  external state are unchanged. No database target, Coinbase endpoint,
  deployment, reset, operator tool, or Git push was invoked.
- Accepted deferral at that closeout: diagnostic evidence included negative
  actual commission, while the then-current FeeManager parser rejected
  negative rates. That production profitability-model question remained a
  separately gated focused review and was not bundled into diagnostic
  hardening.
- Completed implementation objective: Operator Toolbox Safety Stage 3C. Four
  overlapping PostgreSQL probes are replaced by one explicit-target lifecycle
  audit that discloses sanitized scope before connecting, uses one
  repeatable-read/read-only transaction, resolves exchange identity only from
  canonical REST-submission evidence, preserves the flat root/direct-child
  contract, labels evidence authority, and excludes raw payloads. The four
  superseded paths are retired and frozen, and the capability contract now
  covers exactly four retained tools.
- Approval: after focused source, schema, caller, evidence-authority,
  transaction, test, and blast-radius review, the operator approved the Stage
  3C implementation plan on 2026-11-29.
- Validation: the complete local non-external gate passes 1,969 tests with 17
  skipped and 11 external tests deselected. Fake-cursor coverage proves the
  audit contract without opening a database or executing an operator tool.
  Repository-graph build/check reports 370 files, 8,642 symbols, 1,600 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- Next gate: Stage 3E reset-owned candle-backfill hardening remains separately
  gated and requires its own focused review and approval. Stage 3F,
  negative-maker/rebate behavior, the future CLI, and modular-monolith
  checklist item 9 also remain separately gated.
- Completed implementation objective: Operator Toolbox Safety Stage 3B. The
  two superseded network probes, unused legacy ladder generator, its dedicated
  tests, and five tracked version-1 JSON artifacts are retired; their exact
  nine-path absence is frozen, and the capability contract now covers the
  seven retained candidates.
- Completed implementation objective: Operator Toolbox Safety Stage 3A. A
  schema-validated manifest now freezes the exact ten retained Python
  entrypoints' source digests, statically observable capabilities and debt,
  main guards, sole database-write/reset boundary, mutation signatures, and
  direct credential-output sentinel without importing or executing a tool.
- Completed implementation objective: Operator Toolbox Safety Stage 2. The
  corrected 32-file unsupported-tool set is deleted without replacement and
  frozen absent separately from Stage 1. Ten Python tools remain unchanged as
  unapproved Stage 3 candidates; no tool, database, exchange, deployment, or
  reset command was run.
- Completed implementation objective: Operator Toolbox Safety Stage 1. The
  exact 32 approved database/exchange mutation paths, hard-coded or
  contract-invalid diagnostics, and unsafe infrastructure remnants are deleted
  without replacement and frozen absent in regression. No tool was executed;
  runtime, schema, data, exchange, deployment, reset, and retained-tool behavior
  are unchanged. Stages 2 and 3 remain separately gated.
- Completed implementation objective: modular-monolith checklist item 7,
  Stage 7.4 boundary closeout. The production caller/object graph is reviewed;
  the existing regression freezes the exact transport and projection-wrapper
  capability surfaces; the empty item-7 import group remains a permanent
  sentinel; the stale graph startup symbol is corrected; and checklist item 7
  is complete without a runtime behavior change.
- Completed implementation objective: modular-monolith checklist item 7,
  Stage 7.3 instance-owned operator WebSocket transport. `main.py` now composes
  and owns the single transport instance; listener bind failure aborts startup;
  operator ingress remains available through runtime draining; bounded active
  RPC completion precedes socket closure; and execution owners receive only the
  narrow dashboard projection sink. Module-level mutable transport state and
  compatibility lifecycle paths are removed.
- Completed implementation objective: modular-monolith checklist item 7,
  Stage 7.2 typed operator mutations and atomic strategy maintenance. Every
  operator mutation and runtime control now crosses `ExecutionCore`; strategy
  edits are atomically admitted only in `RUNNING`/`PAUSED`; cancel and guarded
  cleanup retain wind-down semantics; generic parent CRUD is replaced by one
  root-only replacement-limit command; and the dashboard retains no orderbook,
  bridge, manager, persistence, or runtime-controller capability.
- Last updated (ET): 2026-11-30.
- Completed implementation objective: public market-data Stage 6.3C. When no
  configured public replica supplies usable heartbeat/ticker evidence for more
  than three seconds, one typed unknown-count all-product boundary is ordered
  before the first admitted recovery ticker. Exact counts remain limited to
  local FIFO discard; both bounded queues preserve merged evidence; and only
  in-progress continuous price/spread holds reset.
- Completed implementation objective: public market-data Stage 6.3B. The
  payload-only 120-180 second public deduplication buckets are replaced by one
  bounded, connection-aware 250 ms occurrence correlator while retaining three
  redundant public connections and normalized channel-plus-event payload
  identity. Same-source repeats and uncertain evidence are admitted; distinct
  replica-generation copies inside one live cohort are suppressed.
- Stage 6.3B implementation base: local `prod` and `origin/prod` at
  `27780bc2` (`Observe redundant public feed health`), with a clean worktree.
- Completed implementation objective: public market-data Stage 6.3A. Every
  public worker now has one stable replica ID and per-open observation
  generation; fixed-size component health records passive sequence/heartbeat
  evidence and staleness without changing ticker admission, deduplication,
  continuity resets, reconnect ownership, readiness, or operator behavior.
- Completed implementation objective: public market-data Stage 6.2. One
  instance-owned `PublicMarketDataComponent` now owns public connection fan-out,
  parsing, cross-replica deduplication, bounded ticker ingress/recovery, ordered
  ticker effects, latest state, telemetry, metrics, and health. `OrderEngine`
  retains the authenticated private feed and execution lifecycle. Both owners
  use one shared mechanical WebSocket runner; checklist item 6 is complete. At
  that checkpoint, Stage 6.3 continuity semantics remained separately gated.
- Completed implementation objective: public market-data Stage 6.1. The
  canonical runtime now composes one metrics tracker, one bounded telemetry
  recorder, and one database adapter; dashboard reads and history hydration
  are injected explicitly; ticker handling performs no telemetry database
  transaction; and UTC replay cannot regress a newer live marker. Public-feed
  ownership and continuity semantics remain separately gated.
- Completed implementation objective: Execution Core stage 5.6. The retained
  `order.py` compatibility API is composed by `main.py` with the shared
  `ExecutionCore` and a narrow detached product-metadata reader. Span
  origination now uses the same atomic application-command admission boundary
  as the dashboard; no bridge or manager capability remains in the adapter,
  and checklist item 5 is complete.
- Completed implementation objective: Execution Core stage 5.4C.5. Hotpoint
  placement, restart hydration, and decay selection now consume one required
  typed persistence capability; accepted roots and exchange identities commit
  atomically; unsafe hydration disables only Hotpoint origination; decay sends
  only the exchange order ID; and cancel responses never claim terminal truth.
- Completed implementation objective: Execution Core stage 5.4C.4. Advanced
  Trade WebSocket user-channel rows are durable provisional cumulative order
  observations, while fully paginated REST historical fills are the only exact
  executions. Two consistent complete REST passes gate terminal effects;
  exchange fill entry IDs make ingestion idempotent; pending work is replayed
  after restart; contradictions quarantine the order and request a runtime
  pause; and the former synthetic-progress, one-to-one reconciliation, and
  manual repair paths are removed.
- Completed documentation objective: the reviewed change workflow is now a
  required repository contract for non-trivial investigation, planning,
  approval, implementation, validation, and closeout across sessions.
- Stage 7.1 implementation base: local `prod` and `origin/prod` were at
  `f2778c59` when implementation began.
- Stage 7.2 implementation base: local `prod` and `origin/prod` were at
  `30823529` when implementation began.
- Completed implementation objective: Execution Core stage 5.3. Typed
  projection and hook ports are injected into the engine and manager;
  `main.py` composes the existing dashboard publishers and registry
  implementations; callback order and failure policy are preserved; and the
  exact boundary debt is reduced from 23/35/7 to 16/34/7.
- Completed implementation objective: Execution Core stage 5.4A. The unused
  parallel conditional lifecycle, its exclusive schema/configuration, and its
  dedicated test/manual-tool surfaces are removed.
- Completed implementation objective: Execution Core stage 5.4B.4.
  `MoveManager` consumes required `CancelledOrderMovePersistence` and contains
  no database import; `OrderEngine` constructs it through one path; and the
  original adapter delegated nine operations to canonical helpers using its
  explicit database client. That boundary stage initially preserved existing
  SQL, locks, multi-call transactions, return conventions, and failure
  behavior. Separately approved cancelled-parent follow-ups now own transaction
  corrections within the same port. Remaining Stage 5.4C persistence-port work
  is separately gated.
- Completed implementation objective: Execution Core stage 5.4C.1. The unread
  `OrderBook.db_module` constructor, state, property, setter, engine assignment,
  and composition/stress-harness wiring are removed. No persistence behavior or
  frozen debt total changes; the two exact broad-capability records are
  narrower.
- Completed implementation objective: Execution Core stage 5.4C.2.
  `StealthOrderManager` now consumes required `StealthOrderPersistence` and
  `StealthParentPersistence` capabilities and contains no database import, raw
  SQL, or raw database-client capability. The existing adapter supplies both
  ports through canonical helpers using one explicit client; bridge active-ID
  reconciliation is manager-owned, and the duplicate bridge reveal-audit path
  is removed.
- Completed implementation objective: Execution Core stage 5.4C.3.
  `OrderEngine` now consumes required `EngineParentPersistence` for its five
  parent/flat-lineage operations and no longer accepts or stores a database
  module. The existing explicit-client adapter implements the port through
  canonical helpers. Invalid adoption paths, the dead dynamic child-duplicate
  probe, phantom `order_child` diagnostics, unsupported associated tools, and
  their unused dependency are removed. Stage 5.4C.4 is now complete as the
  separately approved exact-execution cutover described above.
- Completed implementation objective: Operator Console stages 1 and 2A. The
  server, both retained HTML clients, and runtime healthcheck use one strict
  versioned JSON-RPC contract with explicit dispatch, correlation, named
  notifications, bootstrap, structured errors, and lossless backup version 2.
  The executable schema now contains ordinary maps for all 18 method params
  and results plus all four notification payloads. Python validates each
  JSON-normalized handler result against its originating method before success
  emission. RFC 3339 timestamps, stable nested DTO fields, and span/cancel
  discriminants are asserted; producer defects fail closed as one correlated
  indeterminate internal error. The adapter sends that error before attempting
  each projection requested by the completed handler; projection failures are
  isolated and never change the terminal response. Newly registered sockets
  receive no notifications until a valid bootstrap response is sent, then get
  fresh targeted runtime and stealth catch-up projections. Direct correlated
  runtime-health reads remain available without notification activation.
- Accepted but not active: Operator Console Stage 2B and stages 3-6. The pinned
  Node/npm prerequisite, future generated-binding requirement, locked
  TypeScript/Vite build, static-delivery, setup, release, and deployment
  contract remains in `design_specs/OPERATOR_CONSOLE.md`; no generator or
  frontend build-chain source has been added yet. The focused Stage 2B plan
  still requires its implementation boundary to be approved before source
  changes.
- Completed implementation objective: make `main.py` the sole process
  composition root and make configuration imports passive. One REST adapter,
  one shared `OrderBook`, and explicit consumer readers are now wired in
  `main`; `dashboard_server.py` is embedded, `main_place_order.py` is removed,
  and the former configuration import cycle and all item-4 forbidden edges are
  retired.
- Completed implementation sequence: follow-up reveal-direction persistence,
  parent/child strategy authority, percentage-relative follow-up threshold
  inversion, programmatic span consistency, deterministic span planning, and
  durable execution-ownership status projection are committed through
  `4651848d`.
- Retention policy: current documentation, handoff, and design specs only;
  remove rejected or superseded material from the active tree and rely on Git
  history as the durable archive.
- Deployment boundary: `__dangerous_delete_all_tables__.py` is an operator-only
  development/reset utility and is never a deployment command. Deployment will
  not run over an existing instance; it uses the guarded additive bootstrap on
  a fresh database explicitly prepared by the operator.
- The automation reuses `scripts/run_tests.sh`, `database.schema`, and
  `python -m main` rather than introduce parallel validation, schema, or engine
  paths.

## Completed Numeric-Admission Workflow State

- Stage: `COMPLETE`.
- Completed objective: finite public-ticker numeric admission.
- Implemented behavior: normalize price, bid, ask, and 24-hour volume
  independently before strategy publication; convert unusable present values
  to the existing zero/unavailable sentinel; retain valid sibling fields; pass
  one sanitized payload through strategy, cache, and anchor consumers; feed
  parsed values to projections, telemetry, metrics, and adaptive fee state;
  expose fixed per-field counters and one warning per affected field.
- Implementation base: clean synchronized `prod` and `origin/prod` at
  `5137331f`, with a passing 372-file/8,824-symbol/1,638-test/207-semantic
  repository-graph baseline check.
- Explicit non-goals: no structural ticker-envelope policy, crossed-quote
  coherence rule, product-key hydration repair, reconnect/retry/deduplication
  change, database/schema/data change, Coinbase request, deployment, reset,
  UI/API/protocol change, Stage 3F, negative-maker/rebate behavior, future CLI,
  modular-monolith item 9, or Git push.
- Risk accepted at that closeout: a structurally malformed ticker row or
  container could still terminate the sole worker because attribution and
  continuity semantics were undefined. Finite crossed quotes could still
  produce a negative spread and satisfy the existing spread condition. Both
  required separate decisions rather than being hidden inside numeric
  admission.
- Approval: the operator approved the complete focused implementation plan on
  2026-11-30. Tests, living documentation, repository-graph reconciliation,
  checklist state, and the task-ending commit are included.
- Validation: the complete local non-external gate passes 2,036 tests with 17
  skipped and 11 external tests deselected; the exact regression gate passes
  1,224 tests with 17 skipped. Changed-Python compilation, `git diff --check`,
  focused finite-admission coverage, and repository-graph build/check pass.
  The graph reports 373 files, 8,844 symbols, 1,647 indexed tests, and 208
  semantic records with no findings or mismatches.
- Later authorization at that closeout: none. Product-key consistency, structural ticker
  envelopes, crossed-quote coherence, Stage 3F, negative-maker/rebate behavior,
  the future CLI, and modular-monolith checklist item 9 remain separately
  gated.

## Completed Automation Checklist

1. `scripts/validate_release.sh` provides the clean-worktree complete-suite,
   graph, diff, and final-cleanliness release gate.
2. `scripts/bootstrap_runtime_database.sh` accepts no confirmation argument;
   it derives the target from all five required `COINBASE_DB_*` values and
   rejects unknown tables or trading rows while permitting candle/tick data.
3. `scripts/deploy_runtime.sh` serializes supported launchers, probes for an
   existing dashboard before and after validation, bootstraps the database,
   forces paused canonical startup, proves stable dashboard health, and owns
   the child in the foreground with graceful signal forwarding.
4. Regression coverage, living documentation, setup guidance, and curated and
   generated repository-graph records are updated. Destructive reset, resume,
   order activity, Git push, and daemonization remain manual or excluded.

## Completed Rollout Checklist

1. Track and commit `scripts/bootstrap_runtime_database.sh`: complete in the
   closeout change that contains this handoff.
2. Refresh the durable handoff: complete in this file.
3. Verify a fresh operator-prepared target read-only, run the guarded additive
   bootstrap, start the engine paused, and observe startup/reconciliation:
   complete against `127.0.0.1:5432/coinbase`.

## Modular Monolith Boundary Checklist

Items 1 through 9 are complete through the approved Stage 9.4 boundary. The
reassessment retains one modular-monolith process; delivered-row purge and
permanent event-identity deduplication remain separately deferred. The
incomplete partial-fill strategy and synthetic execution-progress model are
retired. Public-feed observation Stage 6.3A, occurrence-correlation Stage 6.3B,
and aggregate-continuity Stage 6.3C are complete and validated.

1. Remove the abandoned `StateManager` and generic repository implementation:
   complete and validated; canonical product-type coverage is retained.
2. Remove the superseded `OrderInventory` authority model and dormant
   `OrderStateHookRegistry`; retain and accurately document best-effort stealth
   lifecycle auditing: complete and validated at that checkpoint. Item 9 later
   replaced that interim lifecycle path with atomic outbox production.
3. Declare and enforce the in-process module dependency map: complete and
   validated.
4. Make `main.py` the sole explicit composition root and make configuration
   imports passive: complete and validated. After the approved operator-surface
   cleanup, the source-only contract froze 23 reverse-zone import edges, no
   runtime import cycle, 35 broad/untyped constructor capability surfaces, and
   seven reflection/namespace escape signatures. Stage 5.3 subsequently
   reduced those totals to 16/34/7, stage 5.4A reduced them to 15/33/7, and
   stage 5.4B.1 reduced them to 14/32/7, stage 5.4B.2 reduced them to 13/31/7,
   stage 5.4B.3 reduced them to 12/31/7, and stage 5.4B.4 reduced them to
   11/31/7. Stage 5.4C.1 keeps those totals while narrowing the exact
   `OrderEngine.orderbook` and `OrderEngine.db_module` capability records.
   Stage 5.4C.2 reduces them to 10/30/7 by removing the manager's reverse
   database import and raw database-client capability. Stage 5.4C.3 reduces
   them to 10/29/7 by replacing the engine's database-module capability with a
   narrow parent/flat-lineage port. Retiring the strategy-only minimum-size
   resolver reduces broad capability debt to 10/28/7. Stage 5.4C.4 replaces
   synthetic execution progress with consumer-owned exact reconciliation
   capabilities and reduces the frozen totals to 10/26/6. Stage 5.4C.5 moves
   Hotpoint persistence behind one required typed port, removes the engine's
   reverse database import, narrows the decay cancellation client, and reduces
   the frozen totals to 9/25/6. Stage 5.5 removes the engine's exchange import
   and raw credential capabilities through a required typed WebSocket factory,
   reducing the frozen totals to 8/23/6. The contract explicitly does not claim
   to prove arbitrary runtime aliases or dynamic dispatch. Public market-data
   Stage 6.1 removes three market-data-to-persistence reverse imports and
   reduces the frozen totals to 5/23/6. Stage 6.2 removes the remaining item-6
   reverse imports, four broad engine capability surfaces, and one reflection
   escape, reducing the current totals to 3/19/5 with no runtime import cycle.
5. Add an Execution Core command/query facade while retaining lifecycle and
   transactional writes under one owner. The reviewed proposal and staged blast
   radius are recorded in `design_specs/EXECUTION_CORE.md`; its status is
   `ACCEPTED`. Stages 5.1-5.3 are complete and validated: the typed facade
   exposes runtime status/pause/resume, detached active-order queries, and six
   explicit originating commands. `main.py` composes and installs the one
   facade; every originating command uses one atomic
   `application_command` registration, while cancellation/query/wind-down and
   autonomous worker guards retain their existing contracts. Ordinary placement
   remains managed limit-only with immediate reveal for conventional timing.
   Stage 5.3 also makes `main.py` the sole production composition point for the
   existing projection and hook adapters; execution owners consume narrow typed
   capabilities and use explicit no-ops only when isolated. Callback order,
   failure policy, lifecycle ownership, and best-effort audit delivery are
   unchanged. Stage 5.4A removes the dormant `ConditionalExecutionWrapper`,
   wrapper-only `OrderInterceptionLayer`, exclusive `conditional_orders` table,
   and their configuration/test/manual surfaces. Managed stealth reveal
   conditions plus active fill-ledger, lot, threshold, and profitability
   behavior remain. Other exchange order types remain deferred. Persistence
   Stage 5.4B.1 restores the fill-ledger instrument query, removes its direct
   database import and raw SQL, and injects one required `FillLedgerPersistence`
   capability backed by `DatabaseOrderPersistenceAdapter`. Duplicate inserts,
   database failures, engine fail-soft initialization, cursor locks, and
   per-helper transaction scopes retain their established semantics. Stage
   5.4B.2 moves event-stream initialization and its independent event,
   lifecycle-history, snapshot, and latest-marker writes behind
   `OrderEventStreamPersistence`, implemented by the same adapter. It preserves
   synchronous callback order, best-effort delivery, and per-helper transaction
   scope. Stage 5.4B.3 moves deterministic span parent-row verification behind
   the required `SpanParentOrderReader`, also implemented by the same adapter.
   The read remains within all deterministic rung locks; missing rows and
   database exceptions remain preflight failures before any new write. Stage
   5.4B.4 injects `CancelledOrderMovePersistence` into `MoveManager` and
   `OrderEngine`, removes the manager's reverse database import, and reuses the
   same concrete adapter. The manager's reachable multi-write behavior remains
   unchanged. Stage 5.4C.1 removes the dead `OrderBook.db_module` capability
   without changing persistence behavior. Stage 5.4C.2 injects required stealth
   and parent persistence ports into `StealthOrderManager`, reuses the existing
   concrete adapter, routes bridge reconciliation through a manager-owned
   query, and removes the dead duplicate bridge reveal-audit path. Stage
   5.4C.3 injects required engine parent/flat-lineage persistence, reuses that
   adapter, and removes the invalid adoption and dead `order_child` probe/tool
   surfaces. The incomplete partial-fill strategy is retired. Stage 5.4C.4
   makes REST fill entries exact authority, persists WebSocket rows only as
   provisional observations, and places reconciliation state, retry,
   quarantine, terminal-effect, and fill-ledger reads behind consumer-owned
   capabilities. The former synthetic tracker, matching reconciler, and manual
   repair paths are removed. The durable terminal-follow-up-origination
   checkpoint
   adds the required typed persistence capability and immutable source-kind
   decision, with atomic managed-child/flat-lineage/cancellation-cap commit and
   disposable process claims. Stage 5.4C.5 adds atomic Hotpoint acceptance,
   fail-closed restart hydration, distinct internal/exchange cancellation
   identity, and non-terminal cancel-response classification behind one typed
   persistence port. Stage 5.5 adds required WebSocket client/factory
   protocols, one credential-configured factory composed by `main.py`, fresh
   clients per worker/reconnect, explicit public SDK retry and private
   engine-owned retry,
   and project-exception translation. `OrderEngine` retains connection,
   channel, generation, reconnect, backoff, and cleanup ownership without raw
   credentials or Coinbase/external imports. Stage 5.6 composes the retained
   `order.py` compatibility adapter with that same facade and a narrow detached
   metadata reader, removes its bridge/manager reach-through and the
   dashboard's hidden registration side effect, and preserves legacy request
   and response shaping. Item 5 is complete; its empty debt group remains as a
   regression sentinel.
6. Extract public market-data ownership into an in-process component. The
   reviewed design is recorded in
   `design_specs/PUBLIC_MARKET_DATA_COMPONENT.md`. Stage 6.1 implemented and
   validated explicit tracker/recorder state, bounded best-effort telemetry,
   injected market persistence, monotonic history replay, and dashboard reader
   injection. Stage 6.2 moves public sockets, parsing, deduplication, bounded
   queues/recovery, ticker effects/state, telemetry, metrics, and health into
   one instance-owned component. `OrderEngine` retains private authenticated
   ingestion and execution lifecycle, and both owners use one policy-free
   mechanical connection runner. Complete and validated; item-6 debt is empty.
   Stage 6.3A adds passive stable-replica generation, sequence, heartbeat, and
   staleness evidence without admission or strategy authority. Complete and
   validated. Stage 6.3B replaces minute-scale payload buckets with bounded,
   connection-aware 250 ms occurrence correlation while preserving three
   replicas; complete and validated. Stage 6.3C adds a separate three-second
   aggregate union-liveness tracker, a typed exact-versus-unknown continuity
   boundary, atomic preservation through both bounded queues, and ordered
   reset of only in-progress continuous price/spread holds; complete and
   validated. Passive replica counters retain no strategy or reconnect
   authority, and item-6 debt remains empty.
7. Separate operator WebSocket transport from application commands and read
   projections. Stage 7.1 is complete and validated: one instance-owned store
   owns bounded operator presentation state, while fresh stealth projections
   come from the manager through `ExecutionCore`; the WebSocket transport no
   longer owns or mutates a competing stealth cache, and all read/publication
   paths share the composed runtime catalog and projection owner. The approved
   console Stage 1 framing and Stage 2A complete bidirectional
   schema/producer-validation foundation remain present. Stage 7.2 is complete:
   every mutation/control crosses `ExecutionCore`, the maintenance/wind-down
   guards are atomic, generic parent CRUD is removed, and item-7 import debt is
   empty. Stage 7.3 is complete and validated: `main.py` owns one explicit
   transport instance and its listener/thread/task shutdown; bind failure is a
   startup failure; operator ingress survives `DRAINING`; active RPCs get a
   bounded response-before-close window; and execution owners receive only a
   narrow projection sink. Stage 7.4 re-audits production callers and
   capabilities, freezes the exact constructor surfaces in regression, retains
   the empty import-debt sentinel, and reconciles graph/documentation evidence
   without changing runtime behavior. Complete and validated.
8. Isolate reconciliation and historical auditing behind injected readers and
   explicit repair commands. Stage 8.1 is complete and validated: startup and
   periodic open-set reconciliation share one injected read-only local-status
   capability; canonical SQL remains in `database.order`; malformed local
   evidence fails closed; and the empty item-8 reverse-import group is frozen.
   Stage 8.2 removes the three unused utilities that exposed
   obsolete schema, replacement-counter, missed-fill, and auto-heal models;
   their absence is frozen in regression and the retained List Fills history
   names authoritative execution reconciliation. Complete and validated.
9. Reassess process boundaries and durable messaging only after the in-process
   contracts and failure semantics are stable: complete and validated through
   the approved Stage 9.4 architecture closeout. Placement-attempt recovery,
   the immutable outbox, bounded delivery, idempotent projection, exact
   requeue, and every current
   lifecycle producer form one atomic per-`client_order_id` path. The
   synchronous producer is retired, ordinary cleanup retains delivered
   lifecycle history and snapshots, and the reviewed decision keeps every
   component in one modular-monolith process. The lifecycle dispatcher is the
   first future extraction candidate, but no measured need justifies the
   missing supervision, liveness, deployment, and multi-process locking
   contracts. Delivered-row purge/deduplication remains separately deferred;
   any future split starts a new focused objective.

## Post-Modularization Performance Checklist

The modular-monolith boundary checklist is the prerequisite for this objective,
not its performance completion evidence. Consistency invariants are hard gates;
speed improvements cannot trade away ordering, idempotency, durability,
backpressure, or recovery.

1. `COMPLETE` - Stage 10.0: the objective, current observability and stress
   inventory, critical paths, attribution gaps, staged approval boundaries,
   acceptance contract, checklist, and dedicated repository-graph route are
   codified and validated.
2. `APPROVED` - Stage 10.1: the reproducible measurement contract, workload
   matrix, bounded report schema, harness-only overhead boundary, blast radius,
   and explicit non-goals were accepted by the operator on 2026-12-02.
3. `COMPLETE` - Stage 10.2A: the operator explicitly approved and the
   implementation delivered the harness-only report contract, deterministic
   no-database attributable workloads, validation, documentation/graph
   reconciliation, smoke calibration, and five-repetition baseline on
   2026-12-02. Production owners remain unchanged; the evidence-review stop is
   active.
4. `COMPLETE` - Stage 10.2B: the operator separately approved isolated test-
   database mutation, and the implementation delivered shared-cursor,
   lifecycle, durable-quiescence, and restart/recovery workloads through the
   existing behavior paths. Smoke plus five-repetition baseline, exact UUID
   cleanup, regression coverage, full validation, documentation, and graph
   reconciliation completed on 2026-12-02. Production and live-exchange paths
   remained untouched; the evidence-review stop is active before Stage 10.3.
5. `COMPLETE` - Stage 10.3: the operator explicitly approved the analysis-only
   boundary; the clean no-database rerun and existing isolated-database report
   were compared, variance quantified, evidence ranked, exact-workload
   reference-host ceilings proposed, and one conditional first optimization
   recorded. The evidence does not yet attribute an optimization-ready
   bottleneck or justify a process split.
6. `COMPLETE` - Stage 10.3 confirmation gate: the separately approved
   isolated-database workload measured an already-idle dispatcher using the
   production default poll interval and one post-start committed event. Five
   clean repetitions attribute about 1.01 seconds to append-to-claim while the
   delivery transaction remains about 2 ms, with all correctness, cleanup,
   offline, and resource gates passing. This supplied the target for the later
   separately approved first Stage 10.4 iteration.
7. `COMPLETE` - Stage 10.4 first iteration: one bounded post-commit lifecycle
   wake hint retains the durable poll and reduces identical-workload append-to-
   claim p95 from 1,010.755 ms to 1.380 ms, with every existing correctness,
   fallback, cleanup, offline, and resource gate passing.
8. `DEFERRED` - Stage 10.5: promote stable regression limits and reopen process
   extraction only if a measured Stage 9.4 trigger survives smaller in-process
   remedies.

### Operator-Toolbox Safety Checklist

Status: Stages 1, 2, and 3A-3F are complete through the current implementation
and validation gate. Stage 3E hardens the reset-owned candle path without
executing it or changing best-effort reset success. Stage 3F finalizes the
version-2 reviewed-retained, debt-free, pre-side-effect-disclosure contract
without changing retained tool source. The separately reviewed `market_tick`
precision correction is also complete. Negative-maker/rebate production
behavior and a future CLI remain separately gated. Do not execute a tool or
turn this work into a parallel operator CLI implementation.

### Pending Market-Data Consistency Checklist

1. `COMPLETE`: public market-source and exact execution-product identity are
   explicit across configuration, subscriptions, startup
   metadata, strategy/operator projections, dual-identity `market_tick`
   persistence, warm hydration, lifecycle auditing, and candle-backfill
   defaults. Configured missing/disabled execution targets fail startup and
   USD/USDC instruments are never silently substituted. The complete gate
   passes 2,049 tests with 17 skipped and 11 external tests deselected; the
   exact regression gate passes 1,236 tests with 17 skipped. Repository-graph
   build/check is reconciled at 373 files, 8,896 symbols, 1,658 indexed tests,
   and 208 semantic records.
2. `COMPLETE`: public ticker price, bid, ask, and 24-hour volume now cross one
   finite field-level admission boundary before strategy or presentation
   effects. Invalid present fields become the established zero/unavailable
   sentinel without discarding valid siblings or inventing a continuity cause.
3. `COMPLETE`: ticker envelope/event/row structure is admitted before the sole
   worker; valid configured siblings are preserved; and unattributable
   structure is carried as ordered unknown-count continuity evidence without
   suppressing unexpected downstream failures.
4. `COMPLETE`: a positive finite crossed quote becomes one unavailable
   bid/ask pair before side effects; locked quotes remain valid, valid sibling
   evidence continues, and derived spread consumers share the same coherence
   rule.

### Cancelled-Parent Move Follow-up Checklist

Stage 5.4B.4 originally left these reviewed behavior faults unchanged. Later
work still requires its own focused search, blast-radius review, and operator
approval; completed items record their separately approved repairs:

1. Complete: automatic pending execution now claims the exact pending row and
   atomically creates the replacement root while completing that same audit
   row; it no longer calls manual `move_order` or creates a second completed
   row.
2. Complete: a stale, missing, or concurrently completed pending row creates no
   replacement and is reported as failure. A partial unique index permits one
   unfinished pending row per original root, and only root cancellation may
   trigger it through the engine's injected persistence capability.
3. Complete: `database.order.create_pending_move` now logs only defined pending
   configuration fields when insertion fails, preserving the original database
   failure and its established fail-soft `None` result.
4. Complete as a documentation correction: root status is execution-unit
   state, not aggregate chain state, so it cannot prove move eligibility.
   `can_move_order` is a structural/idempotency preflight; the current automatic
   caller separately enforces root-cancellation-only triggering.
5. Complete: manual replacement-root and completed-audit creation now use
   one persistence capability and one PostgreSQL statement. The root is
   published to memory only after commit; an audit failure rolls back both
   rows. The complete gate passed 1,922 tests with 17 skipped and 11 external
   tests deselected; repository-graph build/check passed with 192 semantic
   records.
6. Complete: completed-only point reads ignore pending intent, deterministic
   ordering selects the latest completed replacement, and sequential premarking
   rejects prior completion. The plural audit reader and stale pending evidence
   remain unchanged. The complete gate passed 1,927 tests with 17 skipped and
   11 external tests deselected; repository-graph build/check passed with 192
   semantic records.
7. Complete: manual moves require a durable move-specific command UUID and
   normalized request fingerprint; exact retries replay the original durable
   IDs, changed reuse conflicts, and manual/automatic completion share one
   parent-row transaction guard. Completed history remains plural. The complete
   gate passed 1,934 tests with 17 skipped and 11 external tests deselected;
   repository-graph build/check passed with 192 semantic records.

### Terminal Follow-up Origination Durability Checkpoint

- Complete: the immutable identity is `(source placement client_order_id,
  FollowUpKind)`, with FILLED and CANCELLED in independent namespaces and
  exchange `order_id` retained only as corroboration. The canonical decision
  table and required persistence port own restart replay.
- Complete: managed-child creation atomically validates terminal source and
  flat-root ownership, inserts the HIDDEN stealth child and flat lineage,
  consumes cancellation capacity only for CANCELLED, and records the first
  decision. Rollback, concurrent-cap, FILLED cap-bypass, immutable no-child,
  duplicate-delivery, restart, and hydration-retry behavior are covered.
- Complete: process-local claims are discarded after a publishable durable
  result and remain only a same-process concurrency fence. Exact economic-value
  matching and historical backfill remain rejected. The retired partial-fill
  strategy was not restored.

## Validation and Maintenance

- Public market-data Stage 6.3B retains three redundant public connections but
  replaces minute-scale payload suppression with atomic, non-refreshing 250 ms
  occurrence cohorts. Source identity is `(replica_id, generation)`; same-source
  repeats and uncertain evidence fail open, state is capped at 10,000 cohorts,
  and no rotation worker remains. The complete local non-external gate passed
  1,908 tests with 17 skipped and 11 external tests deselected. Changed-Python
  compilation and `git diff --check` passed. Repository-graph build/check
  reported 439 files, 8,974 symbols, 1,561 indexed tests, and 203 semantic
  records with no parse findings, fatal errors, history-snapshot errors, or
  mismatches. The executable boundary remains 3/0/19/5, with item 6 empty.
- Public market-data Stage 6.3A binds each redundant worker to one stable
  replica ID, advances a generation on every SDK open, and passively records
  bounded sequence/heartbeat anomalies and staleness before the established
  public filter/admission path. The observations cannot change ticker admission,
  deduplication, queue recovery, reconnect, continuity reset, or strategy state.
  The complete local non-external gate passed 1,896 tests with 17 skipped and
  11 external tests deselected. Changed-Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 437 files,
  8,947 symbols, 1,552 indexed tests, and 203 semantic records with no parse
  findings, fatal errors, or mismatches. The executable boundary remains
  3/0/19/5, with item 6 empty.
- Public market-data Stage 6.2 moves redundant public connections, parsing,
  payload deduplication, bounded ingress/recovery, latest ticker state, ordered
  ticker effects, telemetry, metrics, and health into one instance-owned
  component. The engine retains only private authenticated ingress and execution
  lifecycle; both owners use one policy-free mechanical WebSocket runner. The
  regression gate passed 1,129 tests with 17 skipped. The complete local
  non-external gate passed 1,887 tests with 17 skipped and 11 external tests
  deselected. Changed-Python compilation and `git diff --check` passed.
  Repository-graph build/check reported 435 files, 8,894 symbols, 1,543 indexed
  tests, and 203 semantic records with no parse findings, fatal errors, or
  mismatches. The executable boundary passed at 3/0/19/5 and item 6 is empty.
- Public market-data Stage 6.1 replaces process singletons and ticker-path SQL
  with explicitly composed tracker/recorder state, a bounded best-effort queue,
  and one narrow persistence port backed by the database adapter. Historical
  replay is timestamp-monotonic and treats naive `market_tick.ts` values as
  UTC. The complete local non-external gate passed 1,881 tests with 17 skipped
  and 11 external tests deselected. Changed-Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 432 files,
  8,840 symbols, 1,536 indexed tests, and 202 semantic records with no parse
  findings, fatal errors, or mismatches. The executable boundary passed at
  5/0/23/6; item 6 retains only its two temporary engine-to-market imports.
- Execution Core stage 5.5 moves Coinbase WebSocket construction behind one
  required consumer-owned factory. Public workers and private reconnects get
  fresh clients; public SDK retry remains enabled, private SDK retry is disabled
  for the engine-owned generation loop, and SDK close exceptions translate to
  the project connection error without changing cleanup. The complete local
  non-external gate passed 1,873 tests with 17 skipped and 11 external tests
  deselected. Changed-Python compilation and `git diff --check` passed.
  Repository-graph build/check reported 431 files, 8,798 symbols, 1,530 indexed
  tests, and 201 semantic records with no parse findings, fatal errors, or
  mismatches. The executable boundary passed at 8/0/23/6.
- Execution Core stage 5.4C.5 atomically commits accepted Hotpoint roots and
  execution identities, retains accepted rate slots and pauses on local
  finalization failure, fails closed on unsafe restart history, uses Unix epoch
  seconds for persisted and runtime rate-limit evidence, and sends only
  exchange order IDs to cancellation. The complete local non-external gate
  passed 1,866 tests with 17 skipped and 11 external tests deselected.
  Changed-Python compilation and `git diff --check` passed. Repository-graph
  build/check reported 430 files, 8,774 symbols, 1,523 indexed tests, and 200
  semantic records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4C.4 makes fully paginated REST fills the sole exact
  execution authority, persists WebSocket terminal rows as provisional
  observations, requires two stable complete REST passes before terminal
  effects, and replays pending exact work after restart. Immutable execution
  identity, exact entry-ID deduplication, fill/cancel/rearm distinctions,
  contradiction quarantine, persistence-failure pause behavior, and the
  fresh-schema cutover are covered. The complete local non-external gate passed
  1,850 tests with 17 skipped and 11 external tests deselected. Changed-Python
  compilation and `git diff --check` passed. Repository-graph build/check
  reported 428 files, 8,731 symbols, 1,509 indexed tests, and 196 semantic
  records with no parse findings, fatal errors, or mismatches.
- Durable terminal follow-up origination uses one immutable decision per source
  placement and kind, commits managed child/flat lineage/applicable cancellation
  count atomically, and discards completed process claims after durable
  publication. The complete local non-external gate passed 1,924 tests with 17
  skipped and 11 external tests deselected; mandatory regression passed 1,141
  tests with 17 skipped. Changed-Python compilation, `git diff --check`, and
  repository-graph build/check all passed.
- At its historical checkpoint, partial-fill retirement removed the incomplete
  allocator/origination policy,
  its public and persisted configuration, strategy events, UI controls, and
  feature-only tests while retaining compatibility cumulative-observation,
  synthetic fill-ledger, and match-audit behavior. The reduced compatibility
  watermark remains explicitly
  non-durable across all decomposition fields. The complete local non-external
  gate passed 1,918 tests with 17 skipped and 11 external tests deselected.
  Python compilation and `git diff --check` passed. Repository-graph
  build/check reported 454 files, 8,760 symbols, 1,567 indexed tests, and 194
  semantic records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4C.3 moves the engine's five parent/flat-lineage
  operations behind required `EngineParentPersistence`, reuses the shared
  explicit-client adapter, and removes invalid adoption and dead `order_child`
  compatibility surfaces. SQL, transactions, locks, call ordering, failure
  policy, schema/data, partial-fill, and hotpoint behavior remain unchanged.
  Python compilation, `git diff --check`, and the executable boundary contract
  passed at 10 reverse imports, zero cycles, 29 broad capabilities, and seven
  reflection signatures. The complete local non-external gate passed 1,938
  tests with 17 skipped and 11 external tests deselected. Repository-graph
  build/check reported 455 files, 8,822 symbols, 1,585 indexed tests, and 194
  semantic records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4C.2 moves manager-owned stealth and parent
  persistence behind two required consumer-owned ports, retains serialization
  and failure policy with the manager, routes bridge reconciliation through a
  manager-owned persisted-ID query, and removes the dead duplicate reveal-audit
  path. Python compilation, `git diff --check`, and the executable boundary
  contract passed at 10 reverse imports, zero cycles, 30 broad capabilities,
  and seven reflection signatures. The complete local non-external gate passed
  1,935 tests with 17 skipped and 11 external tests deselected. Repository-
  graph build/check reported 461 files, 8,846 symbols, 1,582 indexed tests, and
  192 semantic records with no parse findings, fatal errors, or mismatches.
- Cancelled-parent move follow-up item 7 adds durable exact replay without
  turning the JSON-RPC correlation ID into command identity or constraining
  completed history to one row per root. Coverage proves exact replay,
  payload/root conflict, canonical UUID validation, same-command races,
  different-command races, manual-versus-automatic arbitration, schema
  bootstrap, rollback, typed adapter delegation, and non-manager price
  boundaries. The complete local non-external gate passed 1,934 tests with 17
  skipped and 11 external tests deselected. Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 459 files,
  8,793 symbols, 1,580 indexed tests, and 192 semantic records with no parse
  findings, fatal errors, or mismatches.
- Cancelled-parent move follow-up item 6 separates completed point state from
  pending intent without deleting either audit shape. Coverage proves pending-
  only rows are not reported as moves, later pending intent cannot mask a
  completed replacement, sequential premarking fails after completion, and a
  legacy completed-plus-pending state retains evidence without becoming
  eligible again. The complete local non-external gate passed 1,927 tests with
  17 skipped and 11 external tests deselected. Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 459 files,
  8,767 symbols, 1,573 indexed tests, and 192 semantic records with no parse
  findings, fatal errors, or mismatches. Concurrent command identity was then
  completed as checklist item 7.
- Cancelled-parent move follow-up item 5 replaces the manual workflow's two
  independently committed writes with one atomic root-plus-audit helper. The
  failure proof confirms a rejected audit foreign key leaves no replacement
  root, and manager coverage confirms no in-memory publication. The complete
  local non-external gate passed 1,922 tests with 17 skipped and 11 external
  tests deselected. Python compilation and `git diff --check` passed.
  Repository-graph build/check reported 459 files, 8,762 symbols, 1,568 indexed
  tests, and 192 semantic records with no parse findings, fatal errors, or
  mismatches. Completed audit multiplicity remains unchanged; nullable history
  ordering and concurrent command identity remain checklist items 6 and 7.
- Full local non-external suite after the StateManager/repository removal: 1,927
  passed, 17 skipped, 11 external deselected, exit 0 on Python 3.14. Database
  success/failure cases use isolated per-test schemas and never clear the suite's
  shared state.
- Bash syntax for all deployment scripts and Python compilation for the schema
  and healthcheck modules: pass. Final diff check: pass.
- The clean-worktree release wrapper passed after the graph closeout at
  `8e8bd8ad`: 1,932 passed, 17 skipped, and 11 external tests deselected.
  Repository-graph validation reported zero parse findings, fatal errors, or
  mismatches, and the final worktree cleanliness check passed.
- Item-2 focused coverage passed 64 tests. The complete local non-external gate
  passed 1,874 tests with 17 skipped and 11 external tests deselected. The lower
  total reflects deletion of obsolete inventory/state-hook tests; retained
  stealth-audit and canonical product-resolution behavior remains covered.
- Item-3 changed no runtime behavior. Its first complete-suite run correctly
  exposed that two apparent subcycles were joined through the eager `external`
  package re-export; the reviewed baseline was corrected to one six-module
  strongly connected component. The final complete local non-external gate
  passed 1,878 tests with 17 skipped and 11 external tests deselected.
- Item-4 first removed the service-locator globals and then migrated every
  production consumer, test fixture, stress harness, and missed-fill operator
  tool to explicit dependencies. The complete local non-external gate passed
  1,879 tests with 17 skipped and 11 external tests deselected after the final
  catalog-refresh failure-atomicity regression was added. Python compilation
  and `git diff --check` also passed; repository-graph closeout is recorded in
  the staged item-4 change.
- The durable design-spec policy, index, template, and accepted item-5 Execution
  Core design changed documentation and context only. The complete local
  non-external gate still passed 1,879 tests with 17 skipped and 11 external
  tests deselected; acceptance does not authorize item-5 source work.
- Execution Core stage 5.1 added four contract tests and no originating command.
  The complete local non-external gate passed 1,883 tests with 17 skipped and 11
  external tests deselected. Python compilation and `git diff --check` passed;
  repository-graph build/check reported 468 files, 7,590 symbols, 1,568 indexed
  tests, 183 semantic records, no parse findings, no fatal errors, and no
  mismatches.
- Execution Core stage 5.2 routes single create, span, import, Rehide, manual
  reprice, and revealed-order move through one atomic application command
  boundary. The complete local non-external gate passed 1,842 tests with 17
  skipped and 11 external tests deselected. Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 454 files,
  7,347 symbols, 1,515 indexed tests, 181 semantic records, no parse findings,
  no fatal errors, and no mismatches.
- Execution Core stage 5.3 replaces seven execution-to-dashboard/integration
  imports with typed injected projection and hook capabilities and removes one
  broad constructor dependency. Python compilation and the source-only boundary
  audit passed at 16 reverse imports, zero cycles, 34 broad capabilities, and
  seven reflection signatures. The complete local non-external gate passed
  1,895 tests with 17 skipped and 11 external tests deselected. Repository-
  graph build/check reported 461 files, 8,693 symbols, 1,542 indexed tests, and
  186 semantic records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4A removes the dormant parallel conditional lifecycle,
  its exclusive schema/configuration, and its dedicated test/manual-tool
  surfaces without changing the managed stealth reveal, fill-ledger, lot,
  threshold, or profitability paths. The canonical fresh schema now contains
  11 required tables, with no destructive migration. Python compilation, the
  executable boundary contract at 15 reverse imports, zero cycles, 33 broad
  capabilities, and seven reflection signatures, and `git diff --check`
  passed. The complete local non-external gate passed 1,891 tests with 17
  skipped and 11 external tests deselected. Repository-graph build/check
  reported 453 files, 8,641 symbols, 1,538 indexed tests, and 186 semantic
  records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4B.1 restores
  `FillLedgerRepository.get_fills_by_instrument`, moves fill-ledger SQL behind
  `FillLedgerPersistence` plus `DatabaseOrderPersistenceAdapter`, and removes
  one reverse import and one broad constructor capability without changing
  duplicate/error or transaction semantics. Python compilation and
  `git diff --check` passed. The complete local non-external gate passed 1,898
  tests with 17 skipped and 11 external tests deselected. The executable
  boundary contract passed at 14 reverse imports, zero cycles, 32 broad
  capabilities, and seven reflection signatures. Repository-graph build/check
  reported 455 files, 8,668 symbols, 1,545 indexed tests, and 186 semantic
  records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4B.2 moves the event publisher's five-call storage
  initialization and four independent audit writes behind
  `OrderEventStreamPersistence`, implemented by the existing concrete adapter.
  It removes one reverse import and one broad constructor capability without
  changing schema, callback order, idempotency, locks, transactions, or
  best-effort failure behavior. Python compilation and the executable boundary
  contract passed. The complete local non-external gate passed 1,905 tests with
  17 skipped and 11 external tests deselected. Repository-graph build/check
  reported 456 files, 8,697 symbols, 1,552 indexed tests, and 186 semantic
  records with no parse findings, fatal errors, or mismatches.
- Execution Core stage 5.4B.3 moves deterministic span parent-row verification
  behind required `SpanParentOrderReader` injection and the existing concrete
  adapter. It removes the bridge's reverse database import without changing
  span lock scope, preflight failure behavior, SQL ownership, exception
  mapping, or transactions. Python compilation, `git diff --check`, and the
  executable boundary contract passed at 12 reverse imports, zero cycles, 31
  broad capabilities, and seven reflection signatures. The complete local
  non-external gate passed 1,910 tests with 17 skipped and 11 external tests
  deselected. Repository-graph build/check reported 457 files, 8,712 symbols,
  1,556 indexed tests, and 186 semantic records with no parse findings, fatal
  errors, or mismatches.
- Execution Core stage 5.4B.4 injects required
  `CancelledOrderMovePersistence` into the move manager and engine, routes both
  engine construction sites through one helper, and delegates the manager's
  nine persistence operations through the existing concrete adapter. It
  removes one reverse import without changing SQL, lock, transaction, return,
  or failure behavior. Python syntax parsing, `git diff --check`, and the
  executable boundary contract passed at 11 reverse imports, zero cycles, 31
  broad capabilities, and seven reflection signatures. The complete local
  non-external gate passed 1,913 tests with 17 skipped and 11 external tests
  deselected. Repository-graph build/check reported 458 files, 8,737 symbols,
  1,559 indexed tests, and 188 semantic records with no parse findings, fatal
  errors, or mismatches.
- Cancelled-parent move follow-up item 3 repairs only the pending-create
  exception logger: database failures now log defined pending configuration
  fields and retain the established fail-soft `None` result. The complete local
  non-external gate passed 1,914 tests with 17 skipped and 11 external tests
  deselected. Repository-graph build/check reported 458 files, 8,738 symbols,
  1,560 indexed tests, and 188 semantic records with no parse findings, fatal
  errors, or check mismatches.
- The reviewed change workflow codifies stage-specific approval, focused
  investigation, blast-radius planning, exact-scope implementation,
  validation, graph reconciliation, and commit/handoff closeout. The complete
  local non-external gate passed 1,914 tests with 17 skipped and 11 external
  tests deselected. Repository-graph build/check reported 459 files, 8,754
  symbols, 1,560 indexed tests, and 189 semantic records with no parse
  findings, fatal errors, or check mismatches.
- Operator Console stage 1 replaced the ad-hoc dashboard wire variants with one
  strict JSON-RPC 2.0 contract, migrated both retained pages and the runtime
  healthcheck, and added a committed method/backup schema. The complete local
  non-external gate passed 1,859 tests with 17 skipped and 11 external tests
  deselected. Python compilation, schema smoke checks, and `git diff --check`
  passed; repository-graph build/check was reconciled in the same change.
- Operator Console stage 2A completes the executable contract for all 18
  method params/results and all four notification payloads, and validates each
  JSON-normalized handler result against its originating method before success
  emission. The complete local non-external gate passed 1,893 tests with 17
  skipped and 11 external tests deselected. Python compilation, schema smoke
  validation, and `git diff --check` passed. Repository-graph build/check
  reported 460 files, 8,631 symbols, 1,540 indexed tests, and 185 semantic
  records with no parse findings, fatal errors, or check mismatches.
- The approved operator-surface cleanup removed five abandoned HTML pages,
  both obsolete terminal consoles, unused dashboard routes/helpers, and their
  obsolete coverage. The complete local non-external gate passed 1,823 tests
  with 17 skipped and 11 external tests deselected. Repository-graph build
  reported 453 files, 7,275 symbols, 1,511 indexed tests, 180 semantic records,
  no parse findings, no fatal errors, and no check mismatches. The final suite
  and graph validation both passed after the source, documentation, and graph
  reconciliation were complete.
- Cancelled-parent move follow-up items 1 and 2 now permit one unfinished
  pending row per root and atomically insert one replacement root while
  completing that exact audit row. Only root cancellation can trigger the
  injected workflow, and no live Coinbase placement occurs. The complete local
  non-external gate passed 1,920 tests with 17 skipped and 11 external tests
  deselected. Python compilation and `git diff --check` passed. Repository-
  graph build/check reported 459 files, 8,761 symbols, 1,566 indexed tests, and
  190 semantic records with no parse findings, fatal errors, or mismatches.
- Cancelled-parent move follow-up item 4 corrects only the documented contract:
  root status is per execution unit rather than aggregate chain eligibility,
  and `can_move_order` is a structural/idempotency preflight. Runtime behavior
  is unchanged. The complete local non-external gate passed 1,920 tests with 17
  skipped and 11 external tests deselected. Python compilation and
  `git diff --check` passed. Repository-graph build/check reported 459 files,
  8,761 symbols, 1,566 indexed tests, and 190 semantic records with no parse
  findings, fatal errors, or mismatches.
- Historical fresh-target proof at rollout time: all 12 then-required trading tables contained
  zero rows before bootstrap; only `market_candle_1m` and `market_tick` retained
  operator-created telemetry/backfill data.
- Historical guarded additive bootstrap: pass; connected identity was database
  `coinbase`, user `postgres`, server `127.0.0.1:5432`, and all 12
  then-required tables verified.
- Historical live startup: `STARTING -> PAUSED`; dashboard authority reported
  admission closed, no stop in progress, no pending startup pause, and zero
  in-flight work. Startup reconciliation found no exchange/DB order drift,
  parent/child hydration was empty and in sync, and authenticated user snapshots
  contained zero open orders. All 12 then-required trading tables remained empty
  after startup.
- The missed-fill audit classified 148 recent REST fills across 106 orders as
  unowned pre-wipe/off-engine history, so it did not backfill them. This is not
  current local order state and will age out of the audit window.
- No production database bootstrap/deployment, destructive database command,
  or order placement/cancellation was used for Stage 2A. Delegated agents
  performed read-only contract, toolchain, deployment, and documentation
  audits; all repository edits remained in the primary implementation path.
  The production database and any engine session were left untouched.

## Local Environment

- `.venv/bin/python3.14` is the supported project interpreter. Setup,
  validation, stress launchers, and documented commands use that explicit
  path; the local generic virtual-environment links target the same binary.
- The installed PostgreSQL package exposes a broken `/usr/bin/pg_config`
  symlink. The validated Python 3.14 environment uses `psycopg2-binary`, so a
  local editable reinstall attempts and fails to rebuild declared `psycopg2`
  from source. Stage 1 adds declared `jsonschema`; it was installed directly
  into the existing environment for validation without changing the database
  driver contract.

## Runtime Boundaries

Current boundaries are documented in `ARCHITECTURE.md` and graph hazards:
pre-reveal parent projection after a logical stop, the lack of one atomic
admission scope across every retained dashboard-originating command,
compatibility volume evaluation, hook-path-dependent lifecycle auditing, and
single-placement zero-fill rearm limits. The raw dashboard placement/cancel
paths and their identifier hazard are removed. Dormant cross-venue and deeper
orphan packages remain in the tree pending a separate focused review rather
than being inferred safe to delete from UI reachability alone. External-test
sandbox settings do not establish SDK endpoint routing. Behavioral fixes or
live validation require a separate operator-approved objective.

The guarded bootstrap requires all five explicit `COINBASE_DB_*` variables and
derives the target solely from them. It verifies identity and fresh trading
state before schema work; duplicate target confirmation is intentionally
absent. `main.py` does not provision the full schema. Deployment forces
`ENGINE_START_PAUSED` until reconciliation and readiness evidence are reviewed.
The wrapper's lock serializes supported launchers and its repeated dashboard
probe narrows startup overlap, but it cannot fence a concurrent direct/manual
`python -m main` process or an independent database writer. Those bypasses
remain unsupported operational races.

## Durable Architecture Recommendation

Status: operator-approved architectural direction with Stage 9.4 documentation
closeout complete. Future extraction still requires a new investigation and
explicit implementation approval and must preserve the existing lifecycle and
identifier invariants. See
`design_specs/PROCESS_BOUNDARY_REASSESSMENT.md`.

1. Evolve the current process into a modular monolith before creating networked
   microservices. Each component must have one instance-owned state boundary,
   an explicit interface, bounded queues, backpressure, and operational metrics.
2. Keep `OrderEngine` as the sole authoritative order-lifecycle host while
   boundaries are extracted. `UserFeedProcessor` is the first completed example:
   it owns authenticated-feed sequencing and dispatch, but calls the engine for
   trading policy and lifecycle mutation.
3. Use `client_order_id` as the internal partitioning, FIFO-ordering, and
   idempotency key. Use exchange `order_id` only at exchange-facing boundaries.
4. Extract a deployment unit only after a measured contention, delivery-lag,
   resource, availability, trust-zone, independent-scaling, or release-cadence
   requirement justifies it. The lifecycle dispatcher is the first future
   candidate because its PostgreSQL handoff is durable. Public market data must
   first replace its synchronous strategy sink with an ordered loss-aware
   transport; an operator gateway must first gain authentication and durable
   command replay; reconciliation must first gain a durable repair-command
   handoff. Strategy evaluation and authenticated user-feed processing remain
   later candidates only after durable ordered messaging is available.
5. Initially keep order placement/cancellation, parent-child lifecycle, fill
   accounting, stealth lifecycle truth, and their transactional database writes
   together under one authoritative owner. Splitting these prematurely creates
   duplicate-order and distributed-consistency risk.
6. Before any process split, provide a durable or replay-safe transport,
   bounded consumers, backpressure, dead-letter or quarantine handling,
   idempotent handlers, per-`client_order_id` ordering, independently observable
   readiness/liveness, supervision, and one declared owner for every state
   mutation. Stealth lifecycle transitions now use atomic outbox production and
   leased idempotent delivery; they no longer use the retired synchronous
   fail-soft producer. A separate lifecycle worker would still require durable
   worker health, deployment ownership, exact requeue signaling, and tested
   multi-process database-lock behavior.
7. Prefer multiple processes or systems for independent scaling; Python threads
   remain suitable for I/O concurrency but are not the primary answer to
   CPU-bound scaling.
8. If an operator console is added, expose a restricted administrative command
   API. Do not add an unrestricted runtime REPL that can bypass lifecycle,
   locking, admission, or persistence boundaries.
