# Module Dependency Contract

Reconciled with the current checkout on 2026-12-01. Current source and tests
remain the evidence for runtime behavior.

## Purpose and Authority

`module_boundaries.toml` is the machine-readable in-process dependency
contract. `tests/regression/test_module_boundaries.py` inspects source syntax
without importing runtime modules and enforces that contract in the normal
test gate.

The contract freezes statically observable dependency and capability debt. It
does **not** claim complete runtime isolation. Python aliasing, monkeypatching,
objects returned by calls, and arbitrary dynamic dispatch can escape a local
AST analysis. Those limits are why later checklist work replaces broad object
and module injection with narrow consumer-owned contracts.

Changing the TOML baseline merely makes a change visible; it does not make a
new dependency architecturally acceptable. Adding or widening a debt entry
requires the same focused search, blast-radius review, and operator approval as
other modular-monolith boundary work.

## Supported Runtime Scope

The contract covers the installed runtime packages plus these supported root
modules:

- composition: `main.py`, `configuration.py`;
- operator modules: `dashboard_server.py`, `operator_projection.py`,
  `operator_api/`, `order.py`;
- shared logging adapter: `logging_service.py`.

Tests, `genai_tools/`, repository-graph tooling, scripts, and unsupported root
diagnostics are not runtime components. Covered runtime modules are forbidden
from importing them. Adding a supported root entry point requires explicitly
adding it to the contract.

## Target Dependency Direction

The current directories are not layers. In particular, `core/` contains both
low-level domain vocabulary and high-level execution orchestration. The
contract therefore classifies modules, with exact overrides, into these zones:

| Zone | Intended responsibility | May depend on |
|---|---|---|
| composition | construct and wire the process | every zone |
| operator | inbound commands and read presentation | operator, execution, domain, market data, reconciliation, logging |
| execution | authoritative trading orchestration | execution, domain, logging |
| reconciliation | drift detection and explicit repair orchestration | reconciliation, execution, domain, logging |
| market data | public market ingestion and derived state | market data, domain, logging |
| persistence | concrete database adapters | persistence, domain, logging |
| exchange | concrete exchange transports/adapters | exchange, market data, domain, logging |
| integration | application hook adapters | integration, execution, domain, logging |
| domain | shared vocabulary and calculation/policy code | domain, logging |
| logging | shared logging adapter | logging |

Stages 5.1-5.6 place `core.execution_core` and `core.execution_ports` in the
execution zone. The facade depends on
domain enums/models, the runtime admission contract, and consumer-owned stealth
command/query protocols; `main.py` supplies the shared runtime controller and
bridge. The facade receives no persistence, exchange, dashboard, or integration
capability. Stage 5.2 moves dashboard origination behind the facade. Stage 5.3
adds narrow projection and hook protocols, makes `main.py` resolve concrete
dashboard/registry adapters, and retires seven exact item-5 reverse imports.
The same stage removes one previously broad manager hook capability because its
constructor parameter is now typed. Stage 5.4A removes the dormant conditional
execution lifecycle, its reverse database import, and its broad database-client
capability. Stage 5.4B.1 then introduces the consumer-owned
`FillLedgerPersistence` protocol and a concrete
`database.execution_persistence.DatabaseOrderPersistenceAdapter`. The fill
repository contains no SQL or database import; the adapter delegates to the
canonical `database.order` helpers without widening their lock or transaction
scope. Stage 5.4B.2 added `OrderEventStreamPersistence` to the same adapter and
removed the publisher's database module and lazy database import. At that
checkpoint event, lifecycle-history, snapshot, and latest-marker writes
remained independent and best effort. Stage 9.2C later retired those lifecycle
writer methods while leaving the ordinary event-stream capability in place.
`main.py` supplies the required capability to `OrderEngine`.
Stage 5.4B.3 adds `SpanParentOrderReader`; the bridge requires that one-method
capability for deterministic span retry verification and no longer imports
`database.order`. `main.py` supplies the same adapter, and the canonical helper
retains its SQL, lock, exception, and transaction behavior. Stage 5.4B.4 adds
`CancelledOrderMovePersistence`; `MoveManager` requires it and no longer
imports `database.order`, while `OrderEngine` constructs the workflow through
one path. The same adapter delegates to canonical helpers with its explicit
database client. Subsequent focused repairs preserve that boundary while giving
automatic and manual replacement creation their own atomic database operations;
the manual capability now combines root and audit creation before in-memory
publication. Stage 5.4C.1 removes the unread `OrderBook.db_module` constructor,
state, property, setter, engine assignment, and composition/stress-harness
wiring. It changes no persistence behavior or debt totals, but the frozen
`OrderEngine.orderbook` surface no longer includes `db_module` and the engine's
database module no longer has an assignment escape.
Stage 5.4C.2 adds required `StealthOrderPersistence` and
`StealthParentPersistence` capabilities. `StealthOrderManager` contains no
database import, raw SQL, or raw-client capability; the bridge performs active
ID discovery through the manager-owned query and no longer contains its dead
duplicate reveal-history path. The existing concrete adapter delegates to
canonical helpers with its explicit client and retains their transaction and
failure boundaries.
Stage 5.4C.3 adds required `EngineParentPersistence`; `OrderEngine` no longer
accepts or stores a database module for parent/flat-lineage operations. The
same concrete adapter delegates the five required operations to canonical
helpers with its explicit client. Existing SQL, locks, transaction scopes,
call ordering, memory-publication ordering, and failure policies are unchanged.
The invalid adoption paths, dead dynamic duplicate probe, phantom
`order_child` diagnostics, and their unsupported tools are removed rather than
converted into a second hierarchy or persistence path. Stage 5.4C.4 adds the
consumer-owned `ExecutionReconciliationPersistence` and `FillLedgerReader`
capabilities. `business.execution_reconciliation` owns exact REST orchestration
in the execution zone; `database.execution_persistence` delegates observation,
fill, retry, quarantine, effect, and read operations to canonical
`database.order` helpers. The engine no longer imports a progress tracker,
synthetic fill writer, or fill reconciler. At that checkpoint, Hotpoint
persistence remained assigned to stage 5.4C.5.
Stage 5.4C.5 adds required `HotpointPersistence`, typed placement/history/
decay records, and a narrow decay cancellation client. `OrderEngine` no longer
imports `database.order`; `main.py` supplies the same explicit-client adapter.
The canonical database helper atomically inserts the accepted Hotpoint root
and execution identity, while strict adapter hydration distinguishes empty
success from unavailable or malformed evidence. The decay worker retains the
internal ID for correlation but sends only the exchange ID to Coinbase. Its
typed cancellation client removes one broad capability record.
Stage 5.5 adds consumer-owned `WebSocketClient` and `WebSocketClientFactory`
protocols. `main.py` constructs one credential-configured concrete factory;
each call returns a fresh Coinbase SDK client and wrapper. `OrderEngine` keeps
connection lifecycle, channel selection, private generation/reconnect, and
cleanup ownership but no longer imports the exchange package or stores raw
credentials. Public SDK retry is explicitly enabled and private SDK retry is
disabled in favor of the engine loop. This retires the last item-5 reverse
import and two broad constructor capabilities.
Stage 5.6 configures the retained `order.py` compatibility API directly from
`main.py` with the shared `ExecutionCore` and a narrow detached
product-metadata reader. Span origination now uses the typed facade request and
atomic application-command admission instead of a process-global bridge;
optional price camouflage no longer reaches through the bridge to its manager.
The item-5 debt group remains empty.
Stage 7.1 adds an instance-owned `OperatorProjectionStore` and routes all
stealth read presentations through `ExecutionCore` to a detached manager
snapshot. Canonical root enrichment now uses one bulk read on the manager's
injected `StealthParentPersistence` after its cache lock is released. The
dashboard no longer imports persistence for export/enrichment and no longer
owns a competing stealth cache.
Stage 7.2 routes every operator mutation and runtime lifecycle operation
through explicit typed `ExecutionCore` methods. The transport retains only the
core and projection capabilities; bridge/manager/runtime-controller
reach-through is removed. Root target and replacement-limit persistence uses
the existing manager ports and concrete database adapter, and guarded cleanup
uses the same explicit-client persistence path. The generic parent CRUD helper
and `database/order_dashboard_helpers.py` are removed. Both item-7 reverse
imports are therefore retired, and the empty debt group remains as a
regression sentinel.
Stage 7.3 replaces the remaining module-level operator listener, client sets,
fanout coordination, event-loop handle, spread window, and dependency
configuration with one `OperatorWebSocketTransport` composed by `main.py`.
Execution and public-market owners receive only the typed
`DashboardExecutionProjectionSink` publication protocol. The composition root
keeps ingress alive through `DRAINING`, then stops and joins the transport after
`STOPPED`; listener bind failure aborts startup. This changes ownership without
adding an import edge, broad constructor capability, or reflection signature,
so the frozen debt sets and totals remain unchanged.
Stage 7.4 closes checklist item 7 after a focused production-object-graph and
caller audit. The existing regression contract now freezes the transport's
exact `ExecutionCore`/`OperatorProjectionStore`/`OperatorStaticAssets` plus
listener-setting constructor surface and the projection wrapper's single
publisher capability. The static adapter is an operator-zone inbound delivery
capability, not application authority, and adds no reverse import edge. The
empty item-7 import group remains a permanent sentinel. No handler split is
required: `dashboard_server.py` is one inbound transport/serialization adapter,
while application authority remains behind the typed core and owner-backed
projection. The unused position projection, local-only cancellation
parent-projection drift, authentication, and durable operator auditing remain
separately tracked concerns rather than hidden prerequisites for this
dependency-boundary closeout.
Stage 8.1 adds the consumer-owned `ReconciliationOrderStatusReader`. The
canonical two-column query remains in `database.order`; the existing
`DatabaseOrderPersistenceAdapter` delegates it through the explicit composed
client; and `main.py` supplies the same narrow capability to startup and
periodic drift passes. Reconciliation modules contain no persistence import,
SQL, writer, or connection lifecycle. Malformed local identity/status evidence
is unavailable rather than silently omitted. Reports and the existing explicit
exact-execution repair commands are unchanged. The item-8 reverse import is
retired and its empty debt group remains a sentinel. Stage 8.2 removes the
three unused operator-looking utilities that exposed obsolete schema,
replacement-counter, missed-fill, and auto-heal models. They had no runtime,
deployment, packaging, or test callers and are not replaced with a second
reader or repair path. Checklist item 8 is complete and validated.
The separately approved terminal-follow-up checkpoint adds required
`TerminalFollowUpPersistence` to `OrderEngine` and `StealthOrderManager`. The
consumer-owned protocol and typed domain records stay in the execution/domain
direction; the existing concrete adapter delegates to canonical
`database.order` helpers using its explicit client. The adapter adds no SQL or
transaction scope. The canonical helper owns the new atomic transaction, so no
parallel repository or reverse import is introduced. Stage 5.4C.4 subsequently
resolves the factual execution-progress boundary while retaining the same
terminal-decision key.
The frozen totals are zero reverse imports, zero runtime import cycles, 19
broad constructor capabilities, and five reflection signatures.

Stage 9.2B added only an enum-backed domain transition value and initially
inactive persistence storage. `database.order` continues to own SQL and
transaction primitives, while `database.schema` continues to own bootstrap
orchestration.

Stage 9.2D adds a delivery-only application edge. The consumer-owned
`StealthLifecycleDeliveryPersistence` protocol stays in `core.execution_ports`;
`business.stealth_lifecycle_delivery` depends on that protocol and typed domain
records, while `database.execution_persistence` delegates to the SQL and
transaction owner in `database.order`. `main.py` composes one dispatcher and
`ExecutionCore` exposes only health plus exact requeue. No business-to-database
import, broker, reverse dependency, or process split is introduced.

Stage 9.2C adds producer capabilities to the existing consumer-owned stealth
persistence protocols. `StealthOrderManager` creates typed transition/state
records; `database.execution_persistence` delegates them to operation-specific
transactions in `database.order`. Placement admission/finalization and terminal
child creation extend their existing atomic owners rather than introducing a
parallel repository. The synchronous lifecycle registry, its manager/engine
constructor edges, and legacy independent lifecycle writer methods are
removed. Delivery remains an in-process business component over its narrow
port, so the cutover adds no reverse import or process boundary.

Stage 9.4 reassesses deployment boundaries without changing this dependency
graph. The project retains one modular-monolith process: zero reverse imports
and narrow ports make future extraction inspectable, but do not prove
cross-process ordering, replay, liveness, supervision, database concurrency,
security, or operational need. The lifecycle dispatcher is the first future
candidate because PostgreSQL already owns its durable handoff; public market
data, the operator gateway, reconciliation, authenticated ingestion, strategy
evaluation, and authoritative trading owners retain synchronous or
transactional in-process contracts. A measured trigger and a separately
approved cross-process contract are required before any deployment-unit
extraction. See `design_specs/PROCESS_BOUNDARY_REASSESSMENT.md`.

Operator Console stages 1 and 2A place `operator_api` in the operator zone. It
owns JSON-RPC framing plus committed inbound param, method-correlated outbound
result, and notification schemas. Stage 2B adds deterministic schema-to-
TypeScript generation, a strict Vite source shell, and
`operator_api.static_assets` for verified ordinary HTTP delivery on the
existing listener. `main.py` composes the static adapter explicitly and the
transport requires only that narrow operator-zone capability. Lifecycle,
persistence, exchange, and admission remain behind the existing application/
domain owners. Result validation selects a schema using the already-decoded
enum method and adds no reverse dependency into execution owners.

Public market-data Stage 6.1 classifies `business.market_data_ports`,
`business.market_metrics`, and `business.market_tick_recorder` as market-data
modules. `main.py` composes their explicit instances with
`database.market_data_persistence.DatabaseMarketDataPersistenceAdapter`.
Business modules contain no database import or SQL; the bounded recorder worker
crosses the persistence interface outside the engine ticker critical section.
At that checkpoint, the two remaining item-6 reverse edges were the deliberate
temporary `OrderEngine` imports retained for Stage 6.2.

Stage 6.2 classifies `business.public_market_data` as market data and
`business.event_processor` as domain. `PublicMarketDataComponent` now owns
public connection fan-out, parsing, cross-replica deduplication, bounded
ingress/recovery, latest-ticker state, ordered ticker effects, metrics,
telemetry, and health. `OrderEngine` retains only private authenticated-feed
and execution-lifecycle ownership. Both consumers receive the same mechanical
`external.websocket_connection.run_websocket_connection` path from `main.py`;
the runner owns no channel, retry, generation, message, or strategy policy.

The product-routing amendment adds no module edge. `configuration.py` derives
public-source and private-execution product sets; `main.py` injects those sets
and the existing resolver into their current owners. Market persistence adds a
source/target field through its existing consumer-owned port. `ExecutionCore`
receives a plain immutable execution-product collection and does not import
configuration or market-data modules.
This empties item 6 and reduces the frozen totals from 5/0/23/6 to 3/0/19/5.
Stage 6.3A additionally classifies `business.public_feed_health` as market data.
It is a same-zone helper owned by the public component, so passive replica
observation adds no reverse edge, cycle, broad constructor capability, or
reflection debt. Stage 6.3B similarly classifies
`business.public_event_correlator` as market data. The component replaces its
domain `EventProcessor` dependency and rotation worker with one same-zone,
bounded 250 ms occurrence correlator; no reverse edge, cycle, broad constructor
capability, or reflection debt is added. Stage 6.3C classifies the pure
aggregate observer in `business.market_continuity` as market data and the
shared immutable `core.market_continuity` evidence contract as domain. Public
market data and execution bridges can therefore share the typed boundary
without either execution importing a market-data owner or market data
importing execution. No reverse edge, cycle, broad constructor capability, or
reflection debt is added; item 6 remains empty.

The separately approved public-ticker numeric-admission amendment keeps that
direction unchanged. `calculation.formatter.safe_finite_float` is a domain
helper consumed by the market-data owner, execution bridge, and fee policy;
it adds no market-data-to-execution import. Field admission remains owned by
`PublicMarketDataComponent`, while the bridge and fee manager defend their
existing direct compatibility boundaries without adding a capability.

The public-ticker structural-admission amendment also preserves that direction.
`PublicMarketDataComponent` owns raw correlation, structure filtering, and the
existing typed continuity handoff. The shared enum and immutable boundary stay
in `core`; the bridge consumes the same capability it already required. No
reverse import, cycle, constructor capability, or parallel recovery owner is
added.

The crossed-quote amendment likewise adds no ownership edge or capability.
`calculation.formatter.safe_bid_ask_spread` is a pure domain helper consumed by
market-data, execution, operator, and persistence compatibility boundaries;
`PublicMarketDataComponent` remains the authoritative public admission owner.
`PublicTickerQuoteFault` stays shared domain vocabulary, and downstream callers
defend only their already-supported direct entrypoints. No market-data owner is
imported by execution, operator, or persistence code.

These directions describe the target modular monolith. Reverse-edge debt uses
exact entries rather than broad package exemptions. Items 4 through 8 have
retired their forbidden edges and retain empty groups in the machine contract
so regression remains visible:

- item 6: empty after Stage 6.2 extracted public-feed ownership; retained as a
  regression sentinel;
- item 7: complete after Stages 7.1-7.4; its debt group is empty and retained as
  a regression sentinel;
- item 8: empty after Stage 8.1 injected the local order-status reader; retained
  as a regression sentinel after Stage 8.2 retired the unsupported historical
  audit surfaces without changing runtime dependencies. Item 8 is complete.

Allowed-direction edges may be added without expanding architectural debt.
Every runtime module must still have one declared zone, and any new reverse
edge fails the regression contract.

## Frozen Cycles

The covered runtime import graph currently has no strongly connected
components. The former six-module cycle was retired by making configuration
passive, moving exchange construction/fetching to `external/runtime.py`, and
making `core/orderbook.py` the sole `OrderBook` implementation. The regression
test compares the cycle set exactly, so any new cycle fails review.

## Capability and Reflection Debt

Imports do not expose the full runtime dependency graph. For example, an
injected module or engine instance can provide arbitrary methods through
ordinary attribute access, `getattr`, callbacks, or aliases.

The contract therefore also inventories constructor parameters that are
unannotated or typed as `Any`, `object`, or `ModuleType` and stored directly on
an instance. For each such field it freezes the directly visible:

- member names, including literal `getattr`/`hasattr`/`setattr` probes;
- callable use;
- non-literal attribute lookup;
- direct pass/return/assignment escape targets.

It separately freezes dynamic attribute-name lookup, `locals`/`globals`/`vars`,
dynamic imports/evaluation, `sys.modules`, and direct `__dict__` access. New
uses fail unless the reviewed contract is deliberately changed.

This is a debt budget, not a type system. A previously escaped object can still
be aliased and used beyond what local syntax proves. New component boundaries
must therefore use narrow annotated protocols or facades. New `ModuleType`,
whole-engine, untyped host, or equivalent broad injection is prohibited unless
explicitly reviewed as new architectural debt.

## Maintenance Procedure

When a boundary changes:

1. inspect the source and identify whether the change follows an allowed
   direction or expands debt;
2. prefer removing the dependency or introducing a narrow consumer-owned
   contract;
3. remove stale import, cycle, capability, or reflection entries when debt is
   retired;
4. do not add an exception merely to make the test pass;
5. update this document, `ARCHITECTURE.md`, `MODULES.md`, the repository graph,
   and the modular-monolith checklist when ownership changes;
6. run the complete local non-external validation gate.

---

Last reconciled with checkout: 2026-11-30
