# Design Spec: WebSocket Resilience

| Field | Value |
|---|---|
| Status | `COMPLETE` |
| Operator approval | Full recommended repository stage approved 2026-12-06 |
| Checklist or objective | Safe, self-healing public/private feed continuity |
| Last evidence review | 2026-12-07 against the completed task worktree |
| Implementation | Complete |

## Problem

The Coinbase SDK can reconnect transient WebSocket failures, but a public
connection owner exits after the SDK exhausts its bounded retry loop. Private
feed recovery currently uses a global pause after repeated failures; that pause
has no reason ownership, so it cannot safely recover automatically. The browser
console also reports its own transport as "Live" without independently showing
whether public market data or private user events are usable.

Automation must not depend on an indefinitely perfect socket. It must continue
through isolated public-replica failures, stop only the work whose evidence is
unavailable, prove recovery before reopening admission, and preserve every
manual operator pause.

## Evidence From the Current Checkout

- `business.public_market_data.PublicMarketDataComponent` owns three public
  replicas and aggregate continuity, but each connection runner is one-shot.
- `business.public_feed_health` and the aggregate continuity tracker already
  own replica and union-freshness evidence; no second health model is needed.
- `core.order_engine.OrderEngine.connect_to_user_websocket` already creates a
  fresh private client indefinitely and applies bounded backoff, while
  `core.user_feed_processor` owns AWAITING/BOOTSTRAPPING/LIVE/DESYNC phases.
- `business.execution_reconciliation.ExecutionReconciler.reconcile_startup`
  is the strict, bounded exact-convergence path and accepts the exchange-open
  order set produced by the private snapshot.
- `core.runtime_controller.RuntimeController` is the single origination
  admission owner and already distinguishes originations from cancels, fills,
  and persistence work.
- `bridges.stealth_order_bridge.StealthOrderBridge` is the single owner of
  market-conditioned reveal and anchor-reprice decisions.
- The operator projection already carries browser transport and private-feed
  metrics; public component health has no production publication path.

## Decision

### Public market feed

Each configured public replica remains independently owned and retries for the
process lifetime. When an SDK runner returns or raises after its internal retry
budget, the owner creates a fresh SDK client and retries with capped exponential
backoff. A single failed replica does not affect strategy admission while
aggregate evidence from another replica remains fresh.

An independent component watchdog derives aggregate availability from the
existing continuity tracker. If all public evidence is stale beyond the current
blindness threshold, the component marks the public feed unavailable. The first
subsequent admissible heartbeat or ticker proves recovery and reopens the
public-data gate before that event is dispatched.

Public blindness does not globally pause the engine. It suppresses only work
that needs fresh public evidence: non-time reveal conditions, market-derived
reveal prices, and anchor repricing. Pure time conditions with a configured
limit remain eligible. Existing scheduled work is deferred without consuming
or rewriting its trigger state.

### Private user feed

`RuntimeController` owns a typed private-feed admission interlock independent
of lifecycle state. While the private phase is not LIVE, all new originations
are rejected; cancels, fills, persistence, and reconciliation remain admitted.

A connected socket alone is insufficient recovery proof. Every new generation
keeps the interlock active while the private snapshot is collected, persisted,
and reconciled through the existing strict startup reconciliation path using
the snapshot's exchange-open order IDs. Only successful exact convergence may
mark the feed LIVE and clear that interlock. Failure marks the feed desynchronized
and retries. Existing bounded repeated-failure thresholds escalate to lifecycle
`PAUSED`, which is sticky until an operator resumes it.

Clearing the private-feed interlock never invokes `resume()` and therefore
cannot override a manual or safety pause. Admission-open hooks run only when the
lifecycle is RUNNING and no typed interlock remains.

### Operator visibility

The existing same-origin projection publishes bounded public health and typed
runtime interlock state. The console renders three compact, independent states:
Browser transport, Public market feed, and Private user feed. It does not infer
feed health from browser connectivity.

## Ownership and Invariants

- Internal order identity remains `client_order_id`; `order_id` remains an
  exchange boundary identifier.
- `RuntimeController` is the only admission/interlock authority.
- `OrderEngine` owns private snapshot persistence and exact recovery barrier.
- `PublicMarketDataComponent` owns public clients, health, continuity, and the
  availability transition.
- `StealthOrderBridge` owns whether a reveal/reprice needs public evidence.
- Existing locks and ordered lanes remain authoritative; no parallel feed,
  reconciliation, or command path is introduced.
- Feed-owned recovery cannot mutate lifecycle `PAUSED` state.

## Failure and Transaction Semantics

- Public client construction or runner failures retry indefinitely with capped
  backoff and fresh clients. Shutdown interrupts the wait.
- Aggregate-public blindness fails closed only for market-dependent actions.
- Private recovery fails closed for all originations until snapshot persistence
  and exact reconciliation succeed.
- A private barrier failure retains the interlock, marks DESYNC, and reconnects.
  Repeated failures retain the existing sticky-pause escalation.
- Recovery publication is bounded operational evidence, not durable execution
  authority.

## Scope

- Typed private-feed admission interlock and operator projection.
- Private snapshot-to-reconciliation recovery barrier.
- Lifetime public-replica recovery and aggregate availability watchdog.
- Narrow public-data gating in the existing stealth strategy owner.
- Browser/Public/Private console health and focused documentation/tests.

## Non-Goals

- Changing Coinbase SDK retry internals or subscription topology.
- A second reconciliation implementation or new durable feed-state tables.
- Globally pausing for one replica or aggregate public blindness.
- Historical connectivity charts or feed incident retention.
- Runtime deployment, production database/API mutation, or Git push.
- Choosing/installing a host supervisor or external alert destination in this
  repository stage.

## Alternatives Rejected

- **Never pause on disconnect:** unsafe for private events because fill/order
  state can diverge while originations continue.
- **Globally pause on every disconnect:** unnecessarily stops automation when
  another public replica is healthy and risks conflating feed recovery with
  manual operator control.
- **One shared global pause reason:** cannot safely auto-clear without
  overriding unrelated manual/safety pauses.
- **REST polling as a second live feed:** creates another authority path and
  increases rate-limit exposure; REST remains reconciliation evidence.
- **Replacing the SDK:** much larger blast radius without evidence that its
  transient retry behavior is the defect.

## Staged Plan and Blast Radius

1. Add typed admission interlock semantics and private recovery barrier in the
   existing runtime/user-feed/reconciliation owners.
2. Add self-healing public replica owners, aggregate watchdog, and the narrow
   bridge availability gate.
3. Extend the existing operator projection/schema/frontend with three health
   states and reconcile living documentation.
4. Run focused and complete validation, rebuild/check the repository graph,
   and create a task-specific commit.
5. Separately agree and implement the host process-supervision and external
   alert-delivery contract; this stage requires deployment-specific inputs and
   separate external-side-effect approval.

## Acceptance Criteria

- SDK public retry exhaustion results in a fresh client attempt without process
  restart, with bounded backoff and shutdown responsiveness.
- Losing one public replica does not suppress strategy work while aggregate
  evidence remains fresh; total blindness does suppress only public-data work.
- Fresh public evidence automatically reopens that narrow gate.
- Private phase non-LIVE rejects originations but permits repair/cancel/fill.
- Private recovery cannot become LIVE or reopen admission before strict exact
  reconciliation succeeds.
- Recovery never changes a manual/safety PAUSED lifecycle state.
- Console independently identifies browser, public, and private health.
- Focused tests and the complete regression gate pass; living docs and graph
  evidence match the implementation.

## Open Decisions

None for the approved repository stage. Supervisor technology, restart policy
integration, and external notification destination remain explicit inputs to
the accepted later deployment stage.

## Implementation Mapping

- `core/runtime_controller.py` owns typed, reason-specific origination
  interlocks. `core/execution_core.py`, `dashboard_server.py`, and the operator
  protocol expose the coherent runtime state without changing lifecycle
  `PAUSED` semantics.
- `core/user_feed_processor.py` publishes generation-fenced private-feed phase
  transitions. `core/order_engine.py` keeps the private interlock active until
  every snapshot observation is durable and the existing authoritative startup
  reconciliation reaches exact convergence.
- `business/public_market_data.py` owns process-lifetime fresh-client retries,
  capped backoff, the aggregate-continuity watchdog, and bounded public health
  publication. It reuses the existing replica/continuity trackers.
- `bridges/stealth_order_bridge.py` owns the single narrow public-evidence gate:
  market-conditioned reveal/reprice work waits while blind, while pure time
  conditions using a configured limit remain eligible.
- `operator_api/schema.json` and `operator_console/src/{view-model,view}.ts`
  define and render independent Browser, Public, and Private health. Generated
  protocol types remain schema-derived.
- Focused contracts live in
  `tests/regression/test_{runtime_controller,user_channel_patch_dispatch,public_market_data_component}.py`,
  `tests/unit/test_stealth_order_bridge_scheduler_contract.py`, and the operator
  console view-model/view suites.

## Validation Evidence

- Focused backend integration contracts: 275 passed before the complete gate;
  the six legacy/stub contracts found by the first complete run were corrected
  without weakening process-lifetime recovery and then passed directly.
- Operator console: deterministic protocol generation, lint, TypeScript type
  checking, 122 tests, production build, and asset-manifest verification pass.
- Complete non-external repository gate: 2,256 passed with 11 explicitly
  deselected external tests.
- Python compilation and `git diff --check` pass. Repository graph rebuild and
  check pass with 446 files, 12,737 symbols, 1,796 indexed tests, 223 semantic
  records, and zero parse, fatal, history-snapshot, or mismatch findings.
- No Coinbase call, production database mutation, runtime restart, deployment,
  external alert delivery, or Git push is part of this repository stage.
