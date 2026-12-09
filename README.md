# Coinbase Trading Engine

This repository contains a stateful, multithreaded Coinbase Advanced Trade
engine for operator-managed spot and futures orders, including configured perpetual products. Its primary
workflow is local **stealth orders**: an order remains under local control until
its configured market condition is satisfied, then the engine submits and
tracks the corresponding Coinbase placement.

> [!CAUTION]
> `python -m main` uses the normal Coinbase SDK endpoints and can place or
> cancel live orders after the engine enters `RUNNING`. Startup defaults to
> `PAUSED`, but that pause blocks new originating work only; reconciliation,
> fill handling, cancellations, database writes, and authenticated market or
> account reads can continue.
> `COINBASE_USE_SANDBOX` is an external-test setting and does not turn the main
> runtime into a sandbox.

## Major Features

### Stealth execution

- Local lifecycle states from `HIDDEN` through `PENDING`, `TRIGGERED`,
  `REVEALED`, and terminal outcomes. A stealth order is identified by local
  ownership, not by whether it is temporarily visible on Coinbase.
- Price, spread, and time-based reveal scheduling using ordered ticker evidence
  and monotonic deadlines. Price and spread holds may be zero seconds or require
  a continuous true interval; false, unusable, lost, or temporally disordered
  evidence resets the hold safely.
- Historical row hydration and projection compatibility for cumulative-volume,
  product-ratio, and composite conditions. New originations reject these modes
  until authoritative live inputs and end-to-end semantics are implemented.
- Configured-limit, top-of-book, and midpoint reveal pricing. Top-of-book and
  midpoint are post-only; the persisted pricing policy survives restart.
- Fixed and staged tranche/iceberg reveal sizing. Historical adaptive-sizing
  rows remain inspectable, but new originations reject adaptive sizing because
  its live volume providers are not authoritative.
- Audited manual movement of revealed orders, anchor-based repricing policy,
  confirmed same-order Rehide, and configurable new-child price retreat.
- Reveal threshold offsets follow the configured limit independently for each
  composite condition path. Manual threshold edits reset the corresponding
  saved map; hold-duration edits preserve it.

### Order lifecycle and follow-ups

- Parent/child tracking keyed internally by `client_order_id`; Coinbase
  `order_id` values remain exchange-facing evidence.
- Fill- and cancellation-driven follow-ups with durable source-event decisions;
  managed child, flat lineage, and cancellation-cap consumption commit
  atomically. Partial executions are recorded factually but do not originate
  follow-up strategy orders.
- A strict flat hierarchy: every child links to the original root parent, never
  to another child.
- Per-order target movement, maximum replacement count, and optional hotpoint
  replication.

### Exchange correctness and profitability

- One canonical tick-normalization path for exchange-bound limit prices. The
  normalized effective price is the value persisted, tracked, and submitted.
- Product-aware size quantization and minimum-size validation from
  `products.json` metadata.
- Fail-closed placement classification: only explicit Coinbase success with a
  usable exchange order ID is accepted; rejected or indeterminate responses
  become visible errors instead of passive success.
- Separate Coinbase fee schedules for spot and expiring FCM futures, maker fees
  only for `post_only=true`, taker fees otherwise, and round-trip profitability
  checks that include fixed derivatives costs.

### WebSocket processing and runtime safety

- Redundant public ticker/heartbeat sockets with atomic fan-out deduplication.
- Pre-queue public-ticker structural admission preserves valid configured rows
  while malformed or unattributable structure becomes an ordered unknown-count
  continuity reset instead of terminating the sole ticker worker.
- Field-level finite public-ticker admission before strategy, presentation,
  adaptive-volume, and anchor effects; unusable numeric fields become explicit
  unavailable evidence without discarding valid sibling fields.
- Pair-level quote coherence rejects a positive finite crossed book before any
  quote-dependent effect: both bid and ask become unavailable, while locked
  quotes and valid price/volume evidence remain usable.
- Exactly one authenticated private socket for user, futures-balance, and
  private-heartbeat events.
- Connection-global private sequence validation, paginated snapshot bootstrap,
  bounded queues, and keyed FIFO completion per `client_order_id`. Sequence
  corruption, malformed known payloads, overflow, or snapshot timeout fails
  closed and reconnects rather than processing partial truth.
- Runtime states `STARTING`, `RUNNING`, `PAUSING`, `PAUSED`, `DRAINING`, and
  `STOPPED`, with atomic admission/in-flight accounting and bounded graceful
  shutdown.
- Startup hydration plus strict exchange/local and exact-execution
  reconciliation before decision activation, followed by periodic drift and
  durable exact-fill recovery. Exchange-only orders are reported as
  `unknown_to_local`; they are not reconstructed as stealth orders.

### Persistence, audit, and operator surfaces

- PostgreSQL persistence for parent/child state, stealth lifecycle, reveal and
  move history, authoritative REST fill entries, provisional order-observation
  audit, exact execution/retry/effect state, event stream, and market telemetry.
  The required schema includes a leased lifecycle-outbox delivery pipeline
  with atomic canonical-state producers, complete event-time evidence, retry,
  quarantine, exact requeue, and operator health. The former synchronous
  lifecycle registry is retired; secondary reveal history remains
  non-authoritative.
- One unified TypeScript operator console using the embedded versioned
  JSON-RPC operator transport. The former standalone HTML prototypes are
  retired; the verified console is the only supported browser operator client.
- Optional hotpoint auto-replication with per-order opt-in, rate limiting,
  and decay cleanup. Per-strategy opt-in is the sole enablement gate.
- Optional fail-soft cross-venue market-intelligence libraries remain for
  future reviewed consumers; they do not mutate trading state.

## Getting Started

The development environment is Linux. Commands below use Bash and assume the
repository root is the current directory.

### 1. Prerequisites

- Python 3.14 (the package requires `>=3.14`).
- Standard Linux download/archive tools: `curl`, `tar`, `xz`, `sha256sum`, and
  `flock`. Node.js does not need to be installed globally: setup provisions
  Node.js 26.14.0 with its bundled npm 11.21.3 when the exact pins are not
  already available. Minimal RPM hosts that lack `libatomic.so.1` also need
  `rpmkeys`, `rpm2cpio`, and `cpio` so setup can verify and unpack the pinned
  runtime package without sudo.
- PostgreSQL server/client tools (`initdb`, `pg_ctl`, `pg_isready`, `psql`).
- Coinbase Advanced Trade API credentials authorized for the account and
  products you intend to operate.
- A fresh PostgreSQL trading database for the engine. Runtime tables may be
  absent or empty; preserved `market_candle_1m`/`market_tick` telemetry is
  allowed.
- The configured dashboard TCP port available (`8765` by default).

Do not use `__dangerous_delete_all_tables__.py` as an installation step. It
permanently drops every table in the target database before invoking the same
schema bootstrap used by normal deployment and tests. After schema recreation,
direct script execution preserves the best-effort authenticated Coinbase
candle backfill. It discloses its sanitized target and bounded request plan,
then reports incomplete optional history without changing successful required
runtime-schema recreation into reset failure. The candle table is retained for
future analysis and currently has no runtime reader.

### 2. Install the runtime

```bash
git switch prod
./setup.sh
```

`setup.sh` first reuses an exact Node/npm toolchain or downloads the pinned
official Linux Node archive into the ignored project-local
`.local/node-toolchain/`. The archive must match the tracked SHA-256 digest.
When the verified binary cannot start because `libatomic.so.1` is absent, setup
also verifies the pinned Rocky Linux package checksum and signature and extracts
only that runtime library into the same user-owned toolchain. It never invokes
sudo or a system package manager. Setup then installs the exact frontend
dependency graph with `npm ci`, creates the Python virtual environment,
installs runtime and test dependencies, and provisions the isolated test
PostgreSQL at `127.0.0.1:9876`, including its complete test schema. The
editable install provides the runtime dependencies declared in
`pyproject.toml`, including the Coinbase SDK, PostgreSQL driver, JSON Schema
validator, and dashboard WebSocket version used by this branch.

Setup also configures the supported private operator route when this host is
online in Tailscale. It persists a Tailscale Serve HTTPS/WSS proxy to the
loopback-only listener and writes the detected login/origin contract to the
ignored, mode-`0600` `.local/operator-access.env`. The default
`OPERATOR_ACCESS_SETUP=auto` skips only when Tailscale is unavailable. Use
`OPERATOR_ACCESS_SETUP=required` to fail setup unless the route is configured,
or `OPERATOR_ACCESS_SETUP=skip` only for isolated development without a browser
console. To authorize a login other than this node's Tailscale owner, run:

```bash
OPERATOR_ACCESS_SETUP=required \
OPERATOR_TAILSCALE_LOGIN="operator@example.com" \
    ./setup.sh
```

The configuration is idempotent and refuses Tailscale Funnel or an unrelated
Serve configuration. On the first run, setup may request `sudo` once to assign
the current Linux account as Tailscale's persistent operator; it refuses to
replace a different configured operator. Recheck it at any time with
`./scripts/configure_operator_access.sh --check`.

### 3. Configure the process

Set configuration in the same shell that will launch the engine:

```bash
export COINBASE_API_KEY="<coinbase-api-key>"
export COINBASE_API_SECRET="<coinbase-api-secret>"

export COINBASE_DB_HOST="127.0.0.1"
export COINBASE_DB_PORT="5432"
export COINBASE_DB_NAME="<initialized-database-name>"
export COINBASE_DB_USER="postgres"
export COINBASE_DB_PASSWORD="<database-password>"

# Omit for a first deployment into an empty database. Uncomment exact
# `existing` only when restarting a complete populated canonical database.
# export DEPLOYMENT_DATABASE_MODE="existing"

# deploy_runtime.sh sources the setup-generated loopback/identity settings.
# Source them explicitly only when starting python -m main by hand.
source .local/operator-access.env

# Optional because PAUSED is already the safe default.
export ENGINE_START_PAUSED="true"
```

Do not commit credentials. Product scope, ticker mappings, increments, minimum
sizes, and product-level policy are loaded from `products.json`; startup tries
to refresh product metadata from Coinbase and falls back to that validated
local catalog when the remote catalog is transiently unavailable. `spot` and
`derivatives` are exact execution products; public ticker sources are derived
through the direct `ticker_to_trading` map. Public and private WebSockets use
those separate identities. Coinbase reporting any required product missing or
disabled aborts startup, and the runtime never substitutes USD and USDC
instruments. `default_spot_product_id` controls only the initial operator
selection (`BTC-USDC` in the tracked configuration). A successful startup
refresh rewrites tracked metadata in `products.json` in canonical configured
catalog order while preserving this routing intent. Input mapping order alone
cannot dirty the file; substantive live metadata changes still may. Operator
bootstrap uses that already-selected in-memory execution catalog, so a
cache-write failure cannot make the UI disagree with the live runtime.

The database defaults are `127.0.0.1:5432/postgres` with user/password
`postgres`/`postgres`, so deployment requires every database variable
explicitly. The guarded bootstrap derives its target from those variables and
performs the identity/state check itself. It defaults to strict `fresh` mode:

```bash
./scripts/bootstrap_runtime_database.sh
```

For a restart against populated canonical state, intent must be explicit:

```bash
DEPLOYMENT_DATABASE_MODE=existing \
    ./scripts/bootstrap_runtime_database.sh
```

Both modes refuse missing variables and unknown public tables; telemetry tables
are allowed. Fresh mode rejects trading rows. Existing mode requires all
canonical tables plus nonempty trading state, snapshots every required-table
row count, invokes the same additive and idempotent `database.schema`
implementation, and proves those counts are unchanged afterward. The script
does not delete rows/tables, contact Coinbase, or start the engine. `main.py`
deliberately does not perform full schema DDL.

At runtime, unresolved durable stealth placement attempts are reconciled
against fully paginated authenticated Coinbase order history before stealth
orders are hydrated. Missing, duplicate, incomplete, or contradictory evidence
fails startup closed; the runtime never blindly resubmits a prepared attempt.

### 4. Validate and deploy the complete engine

```bash
./scripts/deploy_runtime.sh
```

`deploy_runtime.sh` first invokes `validate_release.sh`, which requires a clean
worktree, installs from the npm lockfile, checks generated protocol types,
lints, typechecks, unit-tests and builds the console, runs the complete local
non-external suite, checks the repository graph and final diff, and proves the
worktree stayed clean. It then runs the exchange-free reference-host
performance gate once. Deployment fails on a host/runtime mismatch, workload
or configuration drift, correctness/resource failure, or fixed p95 budget
breach; there is no automatic retry. The gate forces the isolated loopback
test database at port `9876`, removes API credentials from its child processes,
and retains only the latest report pair plus evaluation under
`.local/performance-evidence/gate/`. After that gate, deployment verifies the
production asset manifest, performs the guarded runtime-database bootstrap,
forces paused startup, launches the canonical `python -m main` path, and
verifies both correlated `v1.runtime.status` health and the built console's
HTTP health before remaining attached to the engine. Run the launcher under a
foreground process supervisor for durability. One nonblocking per-user
deployment lock covers that complete foreground lifetime. Its `flock`
supervisor closes the lock descriptor before starting deployment work, so the
isolated test database, validation tools, and engine cannot retain the lock
after the launcher exits. It never resets data, resumes trading, places
orders, pushes Git state, or daemonizes itself.

`DEPLOYMENT_DATABASE_MODE` defaults to `fresh`. A normal restart of a populated
runtime database must set exact `existing`; the launcher passes that intent to
the guarded bootstrap and still starts admission paused.

Deployment requires the setup-generated `.local/operator-access.env`, verifies
the retained Tailscale Serve route and forbidden-Funnel invariant, and exports
an ephemeral status-only credential for its local JSON-RPC health probe. It
never binds the Python listener beyond `127.0.0.1`.

`main` is the sole process composition root. It loads settings, constructs one
REST adapter and one shared `OrderBook`, and composes the engine, stealth,
operator projection, compatibility adapter, and reconciliation components.
It also constructs one verified static-asset adapter and one operator transport
instance from the shared `ExecutionCore`, operator projection, listener
settings, and publication interval; execution components receive only its
narrow projection publisher. The same listener serves the production console
over HTTP and upgrades WebSocket requests for JSON-RPC.
The listener must bind before reconciliation proceeds. `main` then owns passive
database hydration, startup reconciliation, decision activation, background
workers, readiness publication, runtime drain, and final transport shutdown.
Operator ingress stays open through `DRAINING` and closes after `STOPPED`.
`dashboard_server.py` exits with guidance when run directly.

Expected state progression is:

1. `STARTING` while local state is hydrated, reconciled, and workers start.
2. `PAUSED` after readiness; the supported deployment launcher rejects an
   explicit false `ENGINE_START_PAUSED` value.
3. `RUNNING` only after an operator resumes the engine.

Wait for `Trading engine startup complete (PAUSED)` before opening the unified
console from the operator workstation. The setup command prints the exact URL;
for this host it has the form
`https://<machine-name>.<tailnet-name>.ts.net/`. The workstation must be
connected to the same tailnet and signed in as the allowed Tailscale login.

The unified console can inspect a paused engine. Its creation composer,
originating Rehide/reprice-now/move-revealed interventions, and backup import
are enabled only while the runtime is exactly `RUNNING` and admitting new
work. Reviewed per-order Cancel remains available as a wind-down action through
`PAUSED` and `DRAINING`. Root target, replacement-ceiling, and price-condition
maintenance remain available in `RUNNING` or `PAUSED`, while lossless active-root
export is read-only and requires only a live session. The Overview recovery
card provides reviewed Resume and exact lifecycle requeue; its separate guarded
cleanup card provides reviewed Clear All through every state except `STOPPED`.

Startup and periodic reconciliation are mandatory. There is no supported
environment bypass: unresolved owned terminal, rearm, retry, effect, or
quarantine work prevents strategy activation instead of being skipped.

### 5. Connect an operator UI

The supported browser route is private Tailscale Serve HTTPS/WSS, not the
Python port. Run this on the engine host to display and verify the retained
route:

```bash
./scripts/configure_operator_access.sh --check
```

Then open the printed `https://...ts.net/` URL in a web browser on the remote
operator system. That system must be connected to the tailnet and signed in as
the login printed by the check. Tailscale Serve terminates TLS, injects the
authenticated tailnet identity, and proxies to `http://127.0.0.1:8765`; the
browser opens its WebSocket on the same HTTPS origin. Do not use the server's
tailnet IP with port `8765`, bind the listener to a tailnet/wildcard address,
or enable Tailscale Funnel.

The console shows runtime, lifecycle, market,
strategy-family, and execution evidence and provides a review-bound composer
for new single stealth orders and deterministic spans plus reviewed per-order
Cancel, Rehide, reprice-now, and move-revealed interventions, root-owned
maintenance, active-root backup portability, explicit runtime recovery, and
reviewed guarded cleanup. `main` reads `DASHBOARD_SERVER_HOST`, which must be
exactly `127.0.0.1`, and `DASHBOARD_SERVER_PORT`, which defaults to `8765`.
Browser assets require an allowed `Tailscale-User-Login`; WebSocket upgrades
additionally require the exact configured HTTPS `Origin`. Server-side
authorization omits runtime Pause and Shutdown from browser capabilities and
rejects them even if a client constructs raw JSON-RPC. See
[dashboard configuration](genai_data/CONFIGURATION.md#dashboard-websocket-listener-dashboard_serverpy)
for parsing rules and Python overrides.

Tailnet policy is the first authorization layer: the tailnet administrator
should grant TCP `443` on this node only to the intended operator identity.
The application identity allowlist is an independent second layer and still
fails closed if that policy is too broad. Tailscale configuration is retained
by `tailscaled`; the generated environment file makes the application side
reproducible and is verified by every supported deployment.

#### Use the unified console

When running from a source checkout, build and verify the production assets
before starting `python -m main`:

```bash
./scripts/operator_console.sh validate
```

The supported deployment launcher already performs this step. Do not open
`operator_console/index.html` directly; open the console from the running
Tailscale Serve URL printed by the access check. The page opens `wss` on that
same origin and automatically requests the authoritative bootstrap.

Confirm all three header badges independently: **Browser** reports this page's
operator WebSocket, **Public** reports aggregate market-feed freshness across
the redundant Coinbase connections, and **Private** reports the authenticated
user feed. Browser **Live** does not imply either Coinbase feed is usable.
Public **Blind** defers market-dependent reveals and repricing while pure
time/configured-limit work can continue. Private **Syncing** or **Desynced**
closes new-origination admission until a fresh snapshot has been persisted and
exactly reconciled; cancels, fills, and repair continue. A red protocol alert
indicates a malformed or unsupported server message and should be investigated
rather than ignored.

Use the three console views as follows:

- **Overview** shows the engine lifecycle and admission state, total and
  categorized in-flight work, lifecycle-delivery health, current market
  observations, logical-strategy status and unresolved-exposure counts,
  repricing activity, fee-regime telemetry, position counts, and the recent
  bounded operator log. Its recovery card keeps global runtime Resume separate from
  exact lifecycle-delivery requeue and requires an immutable review for either
  command. Its separate Clear All card freezes the complete projected logical
  identity set plus runtime and lifecycle evidence before permitting guarded
  destructive cleanup.
- **Strategies** defaults to active strategy families. Select **All** to include
  settled families, or search by client order ID, parent client order ID,
  product, side, or status. Select a root or child to inspect quantities,
  reveal condition, sizing strategy, anchor policy, conservative exchange
  exposure classification, family members, active placement identity, and the
  bounded execution timeline. A terminal order with unresolved exchange
  exposure remains in the active view and is labeled **CANCEL PENDING**; only
  the strict proven-external-close case is excluded. A terminal root also
  remains visible when it contains an active child; a child whose parent projection is unavailable is surfaced at
  the top level with an explanatory tooltip. The selected strategy also owns a
  reviewed intervention card; its disabled actions explain which authoritative
  state or runtime gate is missing. A separate maintenance card always targets
  the family root and reviews future target movement, future replacement
  ceiling, or a price reveal threshold/hold edit independently. The page-level
  backup card exports active roots or reviews an import document without
  coupling portability to whichever row is selected.
- **Compose** builds a new single logical order or deterministic order span.
  Select the product, side, size, requested price(s), price/time-delay/spread
  reveal condition, sizing, pricing/follow-up/target/replacement behavior,
  optional anchor-repricing guardrails, Hotpoint replication, and notes. Single
  orders support fixed or tranche sizing; spans intentionally use fixed sizing
  because the server allocates every rung. The server creation boundary admits
  only price, time-delay, or spread conditions and fixed or tranche sizing.
  Cumulative-volume, product-ratio, composite, and adaptive variants remain in
  the typed schema for historical projection and backup compatibility, but new
  single, span, and import originations reject them before persistence.

The retired prototypes' browser-local draft autosave, local history, and speculative
price/fee calculators are intentionally not migrated. Reviewed immutable
requests, canonical server span plans, authoritative projections, and durable
audit records replace those non-authoritative browser copies.

**Review request** is a safety boundary. It generates the UUID identity and
freezes the exact request. A span is also sent to the read-only
`v1.stealth.plan_span` query, which returns the canonical normalized rung
prices, sizes, parent links, reveal conditions, anchor policies, and derived
`client_order_id` values shown in the review table. Editing any field
invalidates that review. Single-order review labels values as requested because
final product-grid normalization happens at the server creation boundary.

Per-order interventions use the same review boundary. Select the logical order
in **Strategies**, choose **Cancel**, **Rehide**, **Reprice now**, or **Move
revealed**, inspect the immutable target identity and current placement
evidence, then confirm. Move also freezes its requested price and optional
notes. Changing the selection or receiving materially different authoritative
strategy evidence invalidates an unsubmitted review. Every target is tracked
by `client_order_id`; an exchange order ID shown in the review is evidence, not
the command identity.

- **Cancel** persists an automation stop and requests wind-down. It remains
  eligible while paused or draining, but not after `STOPPED`, and can report
  accepted-pending while exchange cancellation is unresolved.
- **Rehide** is available only for a revealed, zero-fill strategy with no
  pending cancellation/rearm. Acceptance records the rearm intent; the
  projection must later prove exact cancellation and a return to `HIDDEN`.
- **Reprice now** requires an active strategy with anchor repricing enabled and
  no pending cancellation/rearm. A successful response may legitimately report
  that zero placements were processed.
- **Move revealed** freezes an explicit replacement price and applies only to a
  revealed strategy with no pending cancellation/rearm. It is a cancel/replace
  operation and is never automatically replayed.

Root-owned strategy maintenance uses three independent reviews. Every command
shows the original root `client_order_id`; selecting a child never changes that
authority. Target movement and replacement-ceiling edits affect future planning
only: they do not rewrite existing placements, committed children, fills, or
the consumed replacement count. Price-condition maintenance is available only
for a price-conditioned root and updates the root plus eligible family
materializations through the existing owner. These edits may be submitted while
the runtime is `RUNNING` or `PAUSED`, but never from stale or disconnected
state. Projection refresh remains the source of truth after success.

The **Backup and import** card has deliberately asymmetric gates:

- **Export active roots** is read-only and available whenever the operator
  session is **Live**. It downloads a lossless version-2 JSON document of active
  logical roots; derived follow-ups are excluded because lifecycle behavior
  regenerates them.
- **Import a backup** accepts version 2, explicit version 1, or the historical
  unversioned export document. Choose a JSON file, inspect its frozen format,
  count, warnings, and bounded entry preview, then confirm only while the engine
  is `RUNNING` and admitting. Version-1/legacy reviews warn that Hotpoint
  replication was not preserved and will default off.
- Import is creation-only and non-atomic. The outcome table reports every
  entry. On a partial result, successful roots are already durable; never replay
  the entire document. A sent import with an unknown outcome is also not
  retryable until the strategy projection is inspected.

The **Reviewed runtime recovery** card also has deliberately separate gates:

- **Resume runtime** is available only from a **Live**, authoritative,
  exactly-`PAUSED` projection with admission closed and no stop in progress.
  Its immutable review freezes the engine/admission, in-flight, and lifecycle
  evidence. Confirming Resume opens global execution admission; admission-open
  hooks can originate exchange work immediately after the transition.
- **Lifecycle requeue** is available only when the lifecycle worker and durable
  storage are healthy and the bounded projection contains a quarantine. Each
  row shows the exact durable `event_id`, owning logical `client_order_id`,
  attempt count, quarantine time, and last error. Review targets that one event;
  success resets its attempt budget, moves it to `RETRY`, and wakes its ordered
  lane without opening trading admission. An idempotent no-change response
  reports the event's current durable status.
- Neither recovery command updates the browser projection optimistically.
  Materially changed review evidence invalidates an unsubmitted review. Only a
  proven pre-send failure permits deliberate resend of the same frozen review;
  a sent, timed-out, disconnected, or otherwise indeterminate command must not
  be replayed until fresh authoritative projections resolve it.

The **Clear all stealth strategies** card is an independent destructive
boundary. It is available from a live authoritative projection in any runtime
state except fully `STOPPED`, matching the server's wind-down admission. Select
**Review Clear All**, inspect every frozen `client_order_id` and its
parent/product/status/quantity/placement evidence, then inspect the frozen
runtime and lifecycle facts. Submission remains disabled until `CLEAR ALL` is
typed exactly.

Clear All stops automation and requests canonical exchange cancellations before
the server considers deletion. If a cancellation fails or remains unresolved,
or durable lifecycle delivery is not settled, the correlated rejection reports
that zero rows were deleted and may show cancellations already requested.
Refresh and create a new review after settlement; do not resend the stale
review. A successful result reports deleted rows and cancellation counts, but
the browser still waits for an authoritative projection instead of removing
rows optimistically. If the sent outcome is unknown, do not retry at all until
exchange, strategy, runtime, and lifecycle evidence resolves it.

A terminal row can retain historical `revealed_size` after its active placement
identifiers have been consumed. Clear All accounts that quantity only when
every accepted placement journal entry has the same exchange identity as a
zero-fill REST `CANCELLED` execution state whose reconciliation is `CONVERGED`,
whose terminal effect is `APPLIED`, and whose two-pass stability proof is
complete. Missing, filled, mismatched, pending, indeterminate, or quarantined
evidence still blocks deletion of every row.

Creation, originating interventions, and import require a **Live** WebSocket,
`RUNNING` admission, and an immutable review. Cancel and maintenance use their
narrower lifecycle gates described above; recovery uses its independent gates
described above. The console distinguishes these outcomes:

- **Submission confirmed** — a correlated success response was validated.
- **Request not sent** — the socket rejected the request before accepting any
  bytes; the exact reviewed request may be retried after the gate recovers.
- **Server rejected the request** — a correlated JSON-RPC error is definitive;
  edit the draft before submitting again.
- **Clear All blocked; no rows deleted** — server guards retained every row,
  although cancellation requests may already have been issued. Refresh and
  create a new review only after settlement.
- **Span partially created** — prior rungs remain durable. **Resume same span**
  explicitly resends the same frozen payload and `span_id`; it never generates
  replacement identities.
- **Import partially completed** — successful entries remain durable and the
  per-entry table identifies failures. The full document is not replayable.
- **Outcome unknown** — a sent command timed out, lost its connection, or
  returned an unusable success envelope. The console does not offer a retry.
  Inspect **Strategies** using the reviewed identities before taking any
  further action.

For an intervention, **Accepted; awaiting projection** means the server durably
accepted intent but the selected projection has not yet established terminal
exchange truth. The console does not optimistically change strategy status.
**Request not sent** permits only a deliberate resend of the exact same frozen
review after connectivity recovers. A rejected or unknown intervention must be
resolved from authoritative projection evidence instead of replayed.

Logical strategy and placement tracking uses `client_order_id`. The separately
labeled exchange order ID is venue evidence only and must not be used to infer
logical ownership. Market rows, navigation rows, logs, and execution evidence
are deliberately bounded browser projections, not substitutes for durable
audit history.

The unified console contains no runtime Pause or runtime Shutdown
controls. Filtering, searching, and selecting rows are browser-local and send
no mutation. Unsupported deferred-condition controls from the retired
prototypes were not carried forward; the server creation boundary rejects
unsupported new policies.

If the page does not reach **Live**, first verify the listener and built assets:

```bash
./scripts/configure_operator_access.sh --check
curl --fail http://127.0.0.1:8765/healthz
```

Run the `curl` on the engine host; `/healthz` is a manifest-only local probe and
does not prove operator authorization. Then check the engine terminal for
identity, origin, bootstrap, or listener errors. The supported remote route is
the generated Tailscale Serve origin; a custom public proxy is not supported.

The console first calls `v1.session.bootstrap`; mutation requests remain disabled
until that response supplies runtime state, products, capabilities, and the
authoritative manager-owned stealth projection. Hydration completes before the
listener starts, and bootstrap reads that owner directly rather than waiting
for a dashboard refresh cache. Every request has a caller UUID and exactly one
correlated terminal response. A new socket is excluded from server
notifications until its successful bootstrap response is sent; it then gets
fresh runtime and stealth catch-up projections before normal live updates.
Correlated read responses such as deployment health remain available without
bootstrap. Legacy ad-hoc `type` messages are unsupported.

Hotpoint replication is an off-by-default option on each created strategy (or
span). That checkbox is the only enablement control; there is no global
Hotpoint kill switch or separate Hotpoint manager.

Use `Ctrl+C` in the engine terminal for the ordinary cooperative drain and
stop. The tracked HTML clients do not currently expose the
`v1.runtime.shutdown` protocol method.

## Validation

The canonical frontend gate is:

```bash
./scripts/operator_console.sh validate
```

It runs `npm ci --ignore-scripts`, verifies deterministic schema-derived
declarations, lints, typechecks, runs unit tests, creates the ignored
`dist/operator-console/` production build, and verifies its Vite manifest.
Source, configuration, the npm lockfile, and generated declarations are
tracked; `node_modules/` and reproducible `dist/` output are not.

The default repository gate is the complete local non-external suite. It uses
an isolated, user-owned PostgreSQL cluster at `127.0.0.1:9876`, stored under
`.local/test-postgres`, and refuses localhost production port `5432` for
test-shaped processes unless explicitly overridden.

Install the repository's test dependencies, then run:

```bash
./scripts/run_tests.sh
```

Pytest also starts the isolated database on demand. Manage it directly with
`./scripts/test_database.sh start|status|stop`. Runtime `COINBASE_DB_*`
settings are ignored by tests; use `COINBASE_TEST_DB_*` only for an alternate
isolated test endpoint.

External Coinbase tests are credential-gated and opt-in; they are not part of
the default validation command.

The recurring performance gate is deliberately deployment-only:

```bash
./scripts/run_performance_gate.sh
```

It requires a clean current commit and the recorded four-CPU Python 3.14.8
reference host, runs both exact five-repetition baselines once without
Coinbase access, and fails without retry. It is not part of ordinary pytest or
`validate_release.sh`; the supported deployment launcher invokes it after
release validation and before any runtime-database bootstrap or engine start.

Use the Linux [deployment checklist](tests/DEPLOYMENT_CHECKLIST.md) for the
complete pre-start ordering. Deployment and live/external validation remain
separate operator-authorized actions.

For a repeatable Linux resource check of the dashboard cancellation hot path:

```bash
./scripts/run_cancel_stress.sh
```

The default workload publishes 20 batches of 1,000 synthetic cancellations
and fails on retained tasks, threads, file descriptors, publisher work, or
configured CPU/memory limits. It does not contact Coinbase or replace the full
test suite.

For the stronger authenticated-envelope → engine → test-database → dashboard
path:

```bash
./scripts/run_cancel_pipeline_stress.sh
```

This exchange-free test defaults to three batches of 100 cancellations,
requires the isolated port-9876 PostgreSQL instance, verifies that all durable
rows were written, and fails if per-order locks, claims, progress records,
parent entries, queues, tasks, or publishers remain active afterward. It also
enforces the dashboard publication rate and a default 32 KiB transmitted-byte
budget per measured cancellation.

For repeated private-feed generation loss followed by a database-backed
process restart:

```bash
./scripts/run_user_recovery_stress.sh
```

This exchange-free harness rejects stale-generation messages, repeatedly
returns the private feed to `LIVE`, persists active external orders, replaces
the engine process state, rehydrates from PostgreSQL plus a venue snapshot,
and verifies terminal cleanup without retained per-order state.

## Project Map

| Path | Responsibility |
| --- | --- |
| `main.py` | Production startup, readiness, reconciliation, and shutdown ordering |
| `core/execution_core.py` | Transport-neutral operator commands, queries, lifecycle control, and atomic runtime guards |
| `core/order_engine.py` | WebSocket connections and parent/child/fill lifecycle |
| `core/execution_ports.py` | Narrow execution persistence, projection, and hook contracts |
| `core/user_feed_processor.py` | Authenticated envelope sequencing, reduction, bounded per-order dispatch, and metrics |
| `core/stealth_order_manager.py` | Canonical stealth lifecycle and exchange mutation logic |
| `bridges/stealth_order_bridge.py` | Stealth hydration, scheduling, and engine integration |
| `bridges/stealth_event_deadline_scheduler.py` | Ordered market-event FIFO and derived deadline heap |
| `calculation/` | Price, size, fee, and profitability calculations |
| `database/order.py` | Canonical trading schema and persistence helpers |
| `database/execution_persistence.py` | Concrete adapter from execution persistence ports to canonical database helpers |
| `database/schema.py` | Canonical ordered additive schema, fresh/existing-state, and required-table verification |
| `scripts/validate_release.sh` | Clean-worktree full-suite, graph, and diff release gate |
| `scripts/performance_budgets.json` | Versioned reference-host workload, evidence, resource, and fixed p95 contracts |
| `scripts/performance_gate.py` | Single data-driven evaluator for the two `performance-baseline/v1` reports |
| `scripts/run_performance_gate.sh` | Clean-checkout, exchange-free deployment performance gate with bounded latest evidence |
| `scripts/bootstrap_node_toolchain.sh` | Checksum-pinned, user-owned Linux Node/npm bootstrap used by `setup.sh` |
| `scripts/operator_console.sh` | Canonical pinned npm bootstrap, frontend validation/build, project-local toolchain discovery, and production-asset verification |
| `scripts/bootstrap_runtime_database.sh` | Guarded runtime identity/state check and schema deployment entry point |
| `scripts/deploy_runtime.sh` | Foreground paused launcher with live dashboard and console health verification |
| `operator_projection.py` | Instance-owned bounded operator presentation state plus fresh stealth/metrics reads |
| `dashboard_server.py` | Instance-owned embedded HTTP/WebSocket operator listener, JSON-RPC dispatch, bounded fanout, and state-notification adapter composed by `main.py` |
| `order.py` | Legacy Python compatibility adapter; originating spans route through the shared `ExecutionCore` |
| `operator_api/` | Strict JSON-RPC framing, verified production static delivery, and complete method-param/result and notification schemas |
| `operator_console/` | Unified TypeScript/Vite operator console and sole supported browser client, with bounded projection state, conservative unresolved-exposure classification, condition/sizing/anchor/repricing/fee monitoring, review-bound single/span creation, per-order interventions, root maintenance, backup portability, explicit recovery, guarded cleanup, and schema-derived client contracts |

Deeper architecture, configuration, and message-contract references are
indexed by [ai-context.md](ai-context.md). Current code, schema, configuration,
and tests remain authoritative for current behavior.

## Current Operational Boundaries

- `PAUSED` is an origination-admission boundary, not database or exchange
  read-only mode.
- Strategy maintenance is accepted atomically only after bootstrap in
  `RUNNING` or `PAUSED`; shutdown either waits for an already-registered edit or
  rejects one that has not started. Managed cancel and guarded cleanup retain
  wind-down admission until `STOPPED`.
- Root target and replacement-limit edits affect future planning only. They do
  not rewrite committed children, fills, or the current replacement counter;
  children remain independent execution units under the root-owned strategy.
- Automatic revealed repricing and manual **Rehide** use one persisted
  cancellation/rearm path for a single fully accounted zero-fill placement.
  Only exact cancellation confirmation returns it to `HIDDEN`; its existing
  reveal condition then owns the next placement. Multi-live exposure layouts
  and partially filled placements are not eligible for this rearm.
- Project **Cancel** persists an automation stop before requesting exchange
  withdrawal. Pending exposure remains visible and protected from deletion;
  racing fills are accounted without enabling new follow-ups. External
  cancellation retains the configured replacement behavior.
- This checkout has no distance-based cancel/re-entry or same-side hidden-order
  retreat policy, enterprise HTTP Admin API, or Spot sweep/campaign service.
- Live exchange validation and external tests require a separately authorized,
  guarded procedure; a passing local suite does not prove live routing.
