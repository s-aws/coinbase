# Design Spec: Unified Operator Console

| Field | Value |
|---|---|
| Status | `IMPLEMENTED` |
| Operator approval | Accepted 2026-11-27; TypeScript/build-chain and Stage 2A decisions confirmed 2026-11-27; prerequisite Execution Core checklist item 7 approved through Stage 7.4 on 2026-11-29; Stages 2B, 3, 4, 5A, 5B, 5C, 5D, 6A, and 6B approved 2026-12-01 |
| Checklist or objective | Replace the experimental browser UIs after the application command boundary is stable |
| Last evidence review | 2026-12-01, Stage 6B complete after frontend, complete local Python, clean release, repository-graph, and paused runtime-restart validation |
| Implementation | Stages 1, 2A, 2B, 3, 4, 5A, 5B, 5C, 5D, 6A, and 6B implemented; prerequisite Execution Core checklist item 7 complete; standalone HTML prototypes retired |

> `IMPLEMENTED` records the completed reviewed target. Stages 1, 2A, 2B, 3, 4,
> 5A, 5B, 5C, 5D, 6A, and 6B are implemented. The unified
> console provides monitoring, review-bound single-order/span creation, and
> reviewed per-order Cancel, Rehide, reprice-now, and move-revealed commands,
> original-root strategy maintenance, active-root backup portability, explicit
> runtime/lifecycle recovery, and reviewed guarded Clear All.
> Stage 6A adds conservative unresolved-exposure parity, fail-closed creation
> policy admission, complete strategy/repricing/fee monitoring, and the legacy
> safety matrix. Stage 6B closes the parity gaps in unit labels, partial-span
> diagnostics, and move audit reason, then retires the HTML prototypes and their
> exclusive tests. The TypeScript console is the sole supported browser client.

## Problem

The two former browser pages were experiments in AI-assisted frontend
development, not a deliberately designed operator workstation. They duplicate
connection state, payload parsing, forms, and lifecycle interpretation; they
also consume message names that are not consistently emitted by the server.
Rearranging those pages before stabilizing the application boundary would have
preserved the wrong design. Execution Core Stages 7.1-7.2 now move read
projection ownership, application admission, mutation coordination, and runtime
control behind explicit composed boundaries. Stage 7.3 supplies one explicitly
composed WebSocket transport that owns its listener, session/fanout state,
event loop, tasks, and retained thread.

The replacement must optimize for safe operator decisions, not preserve the
prototype layout or implementation. It must also be reproducible on a fresh
deployment. A TypeScript source tree that is built only on a developer machine
would not meet that requirement.

## Evidence From the Current Checkout

- `dashboard_server.py` remains an embedded, authenticated WebSocket transport
  with explicit JSON-RPC dispatch behind an exact loopback bind and private
  Tailscale Serve HTTPS/WSS route. Stage 7.1 moved bounded read state
  and fresh owner reads into an instance-owned `OperatorProjectionStore`;
  Stage 7.2 routes every mutation and runtime control through typed
  `ExecutionCore` methods. Stage 7.3 gives one composed
  `OperatorWebSocketTransport` ownership of its listener, thread, event loop,
  sessions, fanout coordination, and periodic tasks; bind failure is a startup
  error and shutdown preserves ingress through `DRAINING`.
- The former `ui_stealth_orders_manager.html` and
  `ui_order_span_builder.html` clients were standalone HTML/JavaScript
  prototypes. Stage 6B retired both after the unified console provided runtime,
  strategy-family, market, lifecycle-delivery, and execution evidence views
  plus reviewed single-order/span creation and reviewed per-order Cancel,
  Rehide, reprice-now, and move-revealed commands, reviewed original-root
  target/replacement/price-condition maintenance, and lossless-v2 export plus
  reviewed v2/v1/legacy import, independent reviewed runtime/lifecycle recovery,
  and reviewed guarded cleanup through the existing command path. One shared
  exposure classifier now governs navigation, selection, interventions, and
  cleanup; overview/detail monitoring includes condition, sizing, anchor,
  status, exposure, repricing, and fee-regime evidence.
- Stage 2B pins Node.js 26.14.0 and npm 11.21.3, commits exact direct
  dependencies and `package-lock.json`, and routes setup, release validation,
  and deployment through `scripts/operator_console.sh`. Setup now provisions
  a missing or mismatched pinned Linux toolchain into the ignored project-local
  `.local/` tree through one checksum-verified helper; reproducible
  `node_modules/` and `dist/operator-console/` output remain ignored.
- `operator_api/schema.json`, protocol enums, explicit server dispatch, the
  unified console, and `scripts/runtime_healthcheck.py` share one JSON-RPC 2.0
  contract. Ghost variants are removed. Backup document version 2
  preserves `enable_hotpoint_replication`; version 1 has an explicit lossy-field
  migration warning.
- The executable schema now provides machine-consumable param/result maps for
  all 20 methods plus all four notification payloads. Python validates each handler result
  against its originating method after JSON normalization and before success
  emission. RFC 3339 formats, stable nested payloads, and real outcome
  discriminants are covered without adding live notification validation to the
  ticker path. Stage 2B's pinned `json-schema-to-typescript` generator compiles
  the ordinary schema maps twice, requires byte-identical output, and compares
  the result with the tracked declarations consumed by the TypeScript shell.
- `operator_api/static_assets.py` verifies `index.html`, the Vite manifest, and
  every referenced built asset before the existing operator listener binds.
  The same host and port serve ordinary HTTP, `/healthz`, and WebSocket
  upgrades; no Vite development server is part of production. Browser assets
  require an allowed Tailscale login, upgrades also require the exact HTTPS
  Origin, and server-side method authorization excludes runtime Pause and
  Shutdown from the browser principal.
- `scripts/deploy_runtime.sh` validates and verifies browser assets before
  startup, verifies the setup-managed Serve/Funnel invariant, then requires
  both status-only credentialed paused JSON-RPC health and matching
  built-console HTTP health before declaring the foreground runtime healthy.
- Execution Core Stages 5.2 and 7.2 supply the atomic originating,
  strategy-maintenance, and wind-down boundaries required before a replacement
  transport or secure CLI can safely issue commands.

## Accepted Design

Build one unified operator console from a new TypeScript source tree using
Vite. The retired pages were feature references only; their DOM, CSS, and
JavaScript were not compatibility constraints.

The console is organized around operator workflows:

1. runtime health, admission state, connectivity, and in-flight work;
2. strategy composition for one managed limit order or a span;
3. active strategy/execution monitoring with parent/child context;
4. explicit interventions: cancel, Rehide, reprice, and move;
5. backup/import with a reviewable summary; and
6. recovery/audit evidence when an exchange-side outcome is uncertain.

One responsive application owns connection state, typed protocol decoding,
request correlation, projections, forms, and notifications. Separate views may
exist inside that application, but there is one client runtime and no second
implementation of a command.

## Ownership and Invariants

| Concern | Owner |
|---|---|
| Application admission and command dispatch | `ExecutionCore` |
| WebSocket authentication, parsing, serialization, and request correlation | operator transport adapter |
| Authoritative lifecycle/persistence mutation | existing bridge, manager, engine, and runtime owners |
| Browser connection/session state and presentation | TypeScript console |
| Production frontend build | one canonical repository script reused by setup, validation, and deployment |
| Static asset delivery | runtime adapter composed by `main.py`; never the Vite development server in production |

The console never infers exchange truth from command acceptance. It renders
authoritative projections and exposes pending/uncertain outcomes explicitly.
Internal tracking remains `client_order_id`; exchange `order_id` is display and
exchange evidence only. Parent/child strategy authority and the flat hierarchy
remain unchanged.

## Protocol Contract

- Commands and queries use versioned, typed envelopes with a caller-generated
  request ID and one correlated terminal response.
- Server-pushed projections/events are distinct from command responses.
- Unknown message versions or variants fail visibly; they are not silently
  ignored as successful operations.
- Lifecycle and permission state control which actions are enabled, but the
  server remains authoritative and must still reject races.
- Validation errors identify fields; operational failures preserve actionable
  stage/evidence such as whether a cancel succeeded before replacement failed.
- Initial connection obtains runtime status plus authoritative order
  projections before mutation controls become available.

The implemented Stage 1 envelope is JSON-RPC 2.0 with versioned `v1.*` methods,
canonical caller UUID IDs, object params, one terminal response per request,
and named server notifications. Batch requests and client notifications are
unsupported. The committed Draft 2020-12 schema is the executable contract;
request IDs provide correlation only, not generic idempotent replay. Stage 2A
completes the bidirectional schema and validates method-correlated handler
results before sending success. Notification payloads are method-specific;
their current Python builders are contract-tested without adding schema work to
the ticker hot path.
The complete reviewed Stage 1 and Stage 2A protocol decisions are retained in
`OPERATOR_PROTOCOL.md`.

## Build and Deployment Contract

The implemented frontend gate includes all of the following:

- a repository-pinned supported Node.js LTS version plus a checksum-pinned,
  user-owned Linux bootstrap used by setup when the exact runtime is absent;
- `package.json` plus a committed npm lockfile; deployments use `npm ci`, never
  dependency resolution without the lockfile;
- strict TypeScript configuration, Vite production configuration, lint/type
  checks, unit tests, and a production build command;
- one canonical frontend bootstrap/build script reused by `setup.sh`,
  `scripts/validate_release.sh`, and `scripts/deploy_runtime.sh` rather than
  three independent command sequences;
- regression coverage proving setup provisions before entering the canonical
  npm path, exact existing pins are reused, project-local pins are discovered,
  and mismatched toolchains still fail clearly outside setup;
- production static-asset serving and health verification before the runtime is
  declared deployable; and
- a documented generated-asset policy. TypeScript source, configuration, and
  the lockfile are tracked. Reproducible `dist/` output is ignored and rebuilt
  during validation/deployment unless a later packaging design explicitly
  changes that decision.

`setup.sh` prepares the pinned user-owned Node/npm toolchain and development
dependencies. Release validation runs frontend checks and a production build.
Deployment reuses the canonical verifier before process startup, verifies the
expected asset manifest and referenced files, and then launches only the built
production assets. The Vite development server is never a production dependency
or deployment entrypoint.

## Failure and Safety Semantics

- A disconnected or stale console disables mutations and does not queue hidden
  trading commands for automatic replay.
- Timeouts remain unknown until a correlated response or refreshed projection
  proves the outcome. Retrying a non-idempotent command requires an explicit
  idempotency contract.
- Pause/shutdown races are resolved by `ExecutionCore` atomic admission, not by
  a browser-side precheck.
- Import reports every entry and partial failure; it never implies an atomic
  multi-order transaction.
- Build, typecheck, test, missing manifest, or static-health failure aborts
  deployment before the engine is started.

## Scope

- One TypeScript/Vite console replacing both current pages.
- Versioned operator protocol and typed client bindings.
- Runtime/status, strategy creation, active monitoring, interventions,
  import/export, and recovery/audit workflows.
- Production static delivery and complete setup/release/deployment integration.
- Accessibility, responsive layout, focused UI tests, complete Python release
  validation, living documentation, and repository-graph reconciliation.

## Non-Goals

- Preserving prototype HTML/CSS/JavaScript structure.
- Adding new exchange order types or changing strategy economics.
- Moving lifecycle authority into the browser.
- Public Internet exposure, Tailscale Funnel, or direct non-loopback listener
  binding. Supported remote access is private Tailscale Serve with independent
  tailnet-policy and application login/origin authorization.
- Implementing the future CLI, although the protocol/application contracts must
  remain reusable by it.

## Alternatives Rejected

- Continue patching both standalone pages: preserves duplicated protocol and
  connection logic and makes operator state diverge between tabs.
- Buildless JavaScript: smaller initial tooling change, but loses strict typed
  protocol exhaustiveness and does not match the approved maintainable-console
  direction.
- Vite development server in deployment: adds a development process and
  dependency resolver to production instead of serving deterministic assets.
- Browser calls directly into bridge/manager-shaped endpoints: recreates the
  application-boundary problem and prevents a secure CLI from sharing behavior.

## Staged Plan and Blast Radius

Each implementation stage requires a focused current-checkout search and blast
radius review before source changes.

1. **Protocol normalization — implemented:** inventory supported
   commands/projections, remove ghost variants, add version/request IDs, close
   import/export field loss, and define typed failure envelopes. Blast radius:
   dashboard protocol, tests, current clients, API documentation.
2. **Build and delivery foundation:**
   - **Stage 2A implemented:** define ordinary schema maps for all method
     params/results and notification params, preserve current legacy payload
     facts, validate method-correlated server results, and structure the schema
     for future generator evaluation. Stage 2B selected and proved the pinned
     generator and artifact policy. Blast radius: `operator_api`, the success
     serialization call, protocol tests/docs, and graph evidence.
   - **Stage 2B implemented:** add the pinned Node/npm prerequisites,
     TypeScript/Vite source shell, locked dependency/bootstrap path, production
     static adapter, and setup/release/deployment integration. Blast radius:
     repository root configuration, scripts, `main.py`, operator transport,
     deployment tests/docs.
3. **Read projections and navigation — implemented:** one same-origin session,
   bootstrap-gated typed notifications, runtime/lifecycle/market overview,
   active/all strategy-family navigation, execution evidence, visible protocol
   failures, bounded client state, and reconnect without command replay. Blast
   radius: `operator_console/`, frontend tests, and living documentation only;
   no backend or schema expansion was required.
4. **Strategy composer — implemented:** one single managed-limit/span composer
   with strict shared reveal/sizing/anchor validation, canonical read-only span
   planning, immutable review identities and payloads, runtime admission gating,
   explicit partial-span resume, and no automatic replay after an unknown
   transport outcome.
5. **Interventions and recovery:**
   - **Stage 5A implemented:** reviewed per-order Cancel, Rehide, reprice-now,
     and move-revealed commands through the existing typed `ExecutionCore`
     path. Reviews freeze `client_order_id`, target projection evidence, and
     any move fields; eligibility reflects runtime admission and lifecycle
     state; accepted-pending and unknown outcomes remain distinct; and no sent
     command is automatically replayed. No backend or schema expansion was
     required.
   - **Stage 5B implemented:** three independently reviewed original-root
     maintenance commands plus read-only lossless-v2 export and frozen-document
     v2/v1/legacy import. Maintenance is available in live `RUNNING` or
     `PAUSED`; import requires `RUNNING` admission, exposes per-entry partial
     truth and legacy Hotpoint-loss warnings, and never replays a sent or
     unknown outcome.
   - **Stage 5C implemented:** independent reviewed runtime Resume and exact
     lifecycle-quarantine requeue controls plus bounded durable quarantine
     evidence. Resume freezes semantic runtime/admission evidence and is gated
     to a live exact `PAUSED` projection; requeue freezes one `event_id` and
     its owning `client_order_id`, crosses no trading-admission boundary, and
     requires healthy lifecycle delivery. Neither path updates projections
     optimistically or replays a sent/unknown outcome.
   - **Stage 5D implemented:** one independently reviewed destructive Clear All
     control through the existing typed wind-down path. The review freezes every
     projected logical `client_order_id`, placement/cancellation evidence,
     semantic runtime/in-flight state, and lifecycle-delivery evidence and
     requires the exact `CLEAR ALL` phrase. Correlated guard failure discloses
     that zero rows were deleted while cancellations may already have been
     requested; only a proven pre-send failure preserves the exact review for
     deliberate resend. The browser never removes rows optimistically or
     replays a sent/unknown cleanup. Browser pause/shutdown controls remain
     outside this plan unless separately justified and reviewed.
6. **Cutover:**
   - **Stage 6A implemented:** one conservative unresolved-exchange-exposure
     classifier governs navigation, default selection, intervention eligibility,
     and cleanup review; terminal ambiguity stays active and cancel-pending.
     New single/span/import originations fail closed for cumulative-volume,
     product-ratio, composite, and adaptive policies while historical persisted
     rows remain projectable. Overview/detail monitoring exposes condition,
     sizing, anchor, status, exposure, repricing, and fee-regime evidence. The
     legacy visibility safety matrix is ported to Vitest. Browser-local draft
     history and speculative calculators are explicitly retired, not migrated.
   - **Stage 6B implemented:** make fractional-versus-quote movement units and
     anchor/maximum-replacement review explicit; render each failed or
     not-attempted span rung before deliberate resume; require the existing
     audited move reason in every move review; retire both standalone HTML
     prototypes and their exclusive tests; and reconcile the complete-suite,
     release, graph, runtime-restart, and living-documentation evidence.

## Acceptance Criteria

- One console covers every retained operator workflow without parallel command
  implementations.
- Every mutation reaches `ExecutionCore`; client state cannot bypass atomic
  admission or lifecycle ownership.
- Protocol variants are typed, versioned, correlated, and covered by server and
  client contract tests.
- A clean Linux host following the non-Node system prerequisites can run
  `setup.sh`, the release gate, and deployment without manually installing the
  pinned frontend runtime.
- Deployment uses the pinned Node/npm version and lockfile, builds production
  assets, verifies them, and never starts the Vite development server.
- The console distinguishes accepted intent, pending exchange confirmation,
  partial failure, indeterminate outcome, and authoritative terminal truth.
- The old pages and exclusive assets are removed only after validated parity.
- Complete non-external tests, frontend checks/build, living docs, and generated
  repository graph all pass.

## Open Decisions

No Stage 2B, Stage 3, Stage 4, Stage 5A, Stage 5B, Stage 5C, Stage 5D, Stage 6A,
or Stage 6B decision remains open. The repository pins Node.js 26.14.0, npm
11.21.3, and exact direct package versions; the lockfile owns the complete
transitive resolution. Browser pause/shutdown controls remain out of scope and
require separate justification, review, and operator approval.

## Implementation Mapping

Stages 1 and 2A are implemented by `operator_api/`, the operator enums in
`core/enums.py`, `dashboard_server.py`, `scripts/runtime_healthcheck.py`, and
operator-protocol regression coverage.
The living wire contract is `API_REFERENCE.md`; the committed executable schema
is `operator_api/schema.json`. Stage 2B is implemented by the pinned root Node
configuration and lockfile, `operator_console/`, the deterministic generator,
`scripts/bootstrap_node_toolchain.sh`, `scripts/operator_console.sh`,
`operator_api/static_assets.py`, the composed
static adapter, the HTTP healthcheck, setup/release/deployment integration, and
their regression coverage. Stage 3 is implemented by `console-state.ts`,
`protocol/session.ts`, `view-model.ts`, and `view.ts` plus focused Vitest
coverage. It reads the existing bootstrap and four notification variants,
retains bounded presentation state, and exposes no mutation controls. Stage 4
is implemented by the strict creation-policy validator, canonical span-plan
query, schema/generated declarations, `strategy-composer.ts`,
`strategy-composer-view.ts`, session outcome classification, and focused Python,
TypeScript, protocol, and DOM coverage. Stage 5A is implemented by
`strategy-interventions.ts`, `strategy-interventions-view.ts`, the typed session
wrappers and mutation-outcome validation, their focused TypeScript/DOM tests,
and the existing server methods; projection state remains authoritative and an
unknown sent command is not replayable.
Stage 5B is implemented by `strategy-maintenance.ts`,
`strategy-maintenance-view.ts`, `strategy-backup.ts`,
`strategy-backup-view.ts`, the five typed session wrappers and strict
result/identity validation, focused controller/DOM/wire coverage, and the
existing server methods. Each maintenance review targets the original root
`client_order_id`; export is read-only; import freezes one exact document and
reports non-atomic per-entry outcomes without automatic replay. Stage 5C is
implemented by `runtime-recovery.ts`, `runtime-recovery-view.ts`, the two typed
session wrappers and strict result/identity validation, focused
controller/DOM/wire coverage, and the existing `ExecutionCore` runtime and
lifecycle-delivery methods. Resume and exact requeue remain separately gated;
only a proven pre-send failure preserves a retryable frozen review. Stage 5D
is implemented by `strategy-cleanup.ts`,
`strategy-cleanup-view.ts`, the strict typed `v1.stealth.clear_all` session
wrapper, controller/DOM/wire coverage, and the existing server wind-down and
guarded transaction. It binds review to the complete projected logical identity
set plus runtime/lifecycle evidence, requires exact destructive confirmation,
surfaces structured blocked cancellation evidence, and preserves projections
until authoritative refresh. Stage 6A is implemented by
`strategy-exposure.ts`, its shared consumers, the creation-policy admission
boundary, `view-model.ts`, `view.ts`, and complete TypeScript/Python safety
coverage. Historical schema variants remain decodable but cannot be newly
originated. Stage 6B is implemented by the unit-aware composer review and
per-rung partial-outcome diagnostics in `strategy-composer-view.ts`, explicit
`StealthMoveReason` selection and review in the intervention controller/view,
focused Vitest coverage, absence guards in operator-protocol regression
coverage, and deletion of the two prototype pages and their three exclusive UI
regression modules.

The prerequisite application boundary is also implemented: every retained
mutation and runtime control reaches `ExecutionCore`, generic parent CRUD is
removed, and the dashboard transport has no bridge, manager, persistence,
orderbook, or runtime-controller capability. The separately implemented
modular-monolith Stage 7.3 composes one instance-owned WebSocket transport and
passes execution/market-data components only its narrow projection wrapper.
