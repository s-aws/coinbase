# Configuration Reference

Reconciled with the `prod` checkout on 2026-11-29. Current source and tests
remain the evidence for runtime behavior.

This document describes active configuration sources in the current codebase.

## 1) Environment Variables

### Coinbase credentials
- `COINBASE_API_KEY`
- `COINBASE_API_SECRET`

Read by `configuration.load_runtime_settings()` when `main()` starts. The
composition root passes them to `external.runtime.build_rest_client()` and
`build_websocket_client_factory()`. Factory construction opens no socket;
`main.py` passes its public builder to `PublicMarketDataComponent` and its
private builder to `OrderEngine`. Neither owner retains raw credentials.
Importing configuration does not read credentials or construct a client.

### Database connection (`database/database.py`)
- `COINBASE_DB_HOST` (default `127.0.0.1`)
- `COINBASE_DB_PORT` (default `5432`)
- `COINBASE_DB_NAME` (default `postgres`)
- `COINBASE_DB_USER` (default `postgres`)
- `COINBASE_DB_PASSWORD` (default `postgres`)

The test suite ignores runtime `COINBASE_DB_*` values and maps the dedicated
`COINBASE_TEST_DB_HOST`, `COINBASE_TEST_DB_PORT`, `COINBASE_TEST_DB_NAME`,
`COINBASE_TEST_DB_USER`, and `COINBASE_TEST_DB_PASSWORD` values into the
process instead. Defaults are `127.0.0.1:9876/postgres` and
`postgres`/`postgres`. `tests/conftest.py` starts the user-owned Linux cluster
through `scripts/test_database.sh` unless `COINBASE_TEST_DB_AUTOSTART=0`, then
runs the non-destructive `database.schema` bootstrap before test collection.
Both test guards block accidental localhost production-port use unless
`ALLOW_PROD_DB=1`.

#### Runtime schema deployment contract

Set every runtime `COINBASE_DB_*` variable explicitly. The guarded database
entry point derives its target only from those variables and verifies connected
database/user identity. `DEPLOYMENT_DATABASE_MODE` defaults to exact `fresh`;
exact `existing` is the only opt-in for a populated canonical runtime database.
The default preparation command is:

```bash
./scripts/bootstrap_runtime_database.sh
```

`scripts/bootstrap_runtime_database.sh` requires all five runtime database
variables and accepts no duplicate target-confirmation argument. In default
`fresh` mode, required runtime tables may be absent or already provisioned for
a retry, but every existing required table must be empty. A populated restart
must be explicit:

```bash
DEPLOYMENT_DATABASE_MODE=existing \
    ./scripts/bootstrap_runtime_database.sh
```

Existing mode requires the complete canonical table set and at least one
trading row. It snapshots every required-table row count, applies the same
ordered additive bootstrap, verifies the complete schema, and fails if any
count changes. Both modes permit only `market_candle_1m` and `market_tick` as
additional public tables; unknown tables fail closed. `database/schema.py`
owns the shared inspection, fresh/existing state verifiers, and idempotent
implementation used by deployment, test provisioning, and reset recreation.
Direct `python -m main` startup deliberately performs no full schema bootstrap.

The complete safe deployment path is:

```bash
./scripts/deploy_runtime.sh
```

It first runs `scripts/validate_release.sh`, then runs the fixed
reference-host `scripts/run_performance_gate.sh` before any runtime-database
bootstrap. That gate requires a clean commit, Python 3.14.8 and the exact
recorded four-CPU Linux host class, exact workload/configuration contracts,
passing correctness, zero exchange calls, zero net thread/file-descriptor
growth, and the versioned p95 budgets in
`scripts/performance_budgets.json`. It forces `COINBASE_TEST_DB_*` to
`127.0.0.1:9876`, removes API and runtime-database variables from its child
processes, runs each existing baseline once, and fails without retry. Its
bounded latest reports and evaluation replace the prior files under ignored
`.local/performance-evidence/gate/`. The deployment then invokes the guarded
runtime-database bootstrap, forces `ENGINE_START_PAUSED=true`, starts the
canonical `python -m main` entry point, and waits for correlated
`v1.runtime.status` proof of stable `PAUSED` health with admission closed and
zero in-flight work. Reconciliation has no runtime bypass. The launcher rejects
an already responding engine and overlapping deployment launchers. It remains
in the foreground; a service/container supervisor must own it for durable
operation.

`__dangerous_delete_all_tables__.py` is not an alternate migration command. It
irreversibly drops the target's public tables before invoking the canonical
bootstrap and must be run only as an explicitly intended manual reset. The
`market_tick` and `market_candle_1m` analytics tables remain owned by their
lazy telemetry paths. `market_tick` DDL, inserts, retention, and history reads
run through `database/market_data_persistence.py`; every operation enters its
single locked lazy-preparation path before table access. Preparation creates
unconstrained numeric price/quote columns and conditionally widens an existing
fixed-scale table through a short-lived independent connection. The live
recorder uses a fixed bounded in-process queue and adds no deployment
prerequisite or canonical-bootstrap migration. After required schema
recreation, direct reset-script
execution preserves the best-effort authenticated Coinbase candle backfill.
It discloses the sanitized database/product/window/request scope before side
effects, validates each response chunk, and emits a structured result. A
nonzero or unexpected ordinary failure is reported but deliberately does not
replace successful required-schema recreation; optional history may therefore
remain incomplete.

### Dashboard WebSocket listener (`dashboard_server.py`)

The supported `python -m main` path resolves listener settings while loading
`RuntimeSettings`, then passes them explicitly to the embedded dashboard
transport. `dashboard_server.py` does not read the environment or construct a
standalone runtime. `main.py` verifies and constructs one
`OperatorStaticAssets` adapter, then constructs one
`OperatorWebSocketTransport` with that adapter, the composed `ExecutionCore`,
`OperatorProjectionStore`, host, port, and publish interval. The same
`ExecutionCore` is installed in the compatibility `order.py`
adapter; that adapter additionally receives the shared detached
product-metadata reader. Originating calls fail closed if the facade dependency
is absent:

| Setting | Resolution | Notes |
| --- | --- | --- |
| Host | `DASHBOARD_SERVER_HOST`; `127.0.0.1` if absent | The only accepted value is exactly `127.0.0.1`; non-loopback, hostname, wildcard, and blank values fail configuration. Remote access uses Tailscale Serve rather than another bind. |
| Port | `int(DASHBOARD_SERVER_PORT)`; `8765` if absent | Blank, non-integer, zero, and values outside `1..65535` raise `ValueError` while `main()` loads settings. |
| State publish interval | `float(DASHBOARD_STATE_PUBLISH_INTERVAL_SECONDS)`; `0.25` if absent | Full latest-state snapshots are emitted at most once per interval during bursts. Values below `0.01` are clamped to `0.01`; invalid values raise `ValueError` while loading settings. Ticker messages use their separate latest-value publisher. |
| Browser identities | comma-separated `OPERATOR_ALLOWED_TAILSCALE_LOGINS` | Exact, case-insensitive Tailscale login allowlist injected by Tailscale Serve. Setup writes the detected value to `.local/operator-access.env`. |
| Browser origins | comma-separated `OPERATOR_ALLOWED_ORIGINS` | Exact HTTPS origins without paths, credentials, query, or fragment. Browser WebSocket upgrades require an exact match and the same policy supplies the CSP `wss` source. |
| Internal health credential | `OPERATOR_INTERNAL_HEALTH_TOKEN` | Optional at construction, but deployment generates and exports at least 32 random characters. This principal may call only `v1.runtime.status`; it cannot bootstrap, receive fanout, or use browser identity/origin headers. |

Set these variables before launching the process. A `RuntimeSettings` snapshot
does not change after loading. The composed transport binds its configured
listener after stealth hydration and before startup reconciliation. A bind
failure aborts startup and the normal runtime drain cleans up every component
that was started. There is no module-level listener or direct server helper.
The built `dist/operator-console/` directory, `index.html`, Vite manifest, and
every manifest-referenced asset are verified before binding. The listener
serves ordinary HTTP requests and upgrades WebSocket requests on the same host
and port. `/healthz` proves the loaded manifest digest and asset count; `/`
serves the unified operator console. Startup logs show the loopback host and
port. The transport disables WebSocket compression, caps browser connections,
message size and queue depth, rate-limits requests per authenticated principal,
and excludes browser sockets from notification fanout until bootstrap succeeds.

The Python listener remains plain HTTP/WS on `127.0.0.1`. The supported remote
boundary is the persistent private HTTPS/WSS route created by
`scripts/configure_operator_access.sh`: Tailscale Serve terminates TLS, injects
`Tailscale-User-Login`, and proxies the same origin to the loopback listener.
The script refuses Funnel and unrelated Serve state, writes the application
identity/origin contract to ignored mode-`0600`
`.local/operator-access.env`, and supports an idempotent `--check`. `setup.sh`
invokes it in `auto`, `required`, or explicit `skip` mode; supported deployment
requires the file, verifies it before sourcing, and checks retained Serve state
before launch. If the node has no Tailscale operator, the first apply requests
`sudo` once to persist the current Linux account as operator; it refuses to
replace a different configured operator.

Ordinary console assets require an allowed Tailscale login. WebSocket upgrades
require both that login and an exact allowed HTTPS Origin. The server advertises
and authorizes the browser capability subset; `v1.runtime.pause` and
`v1.runtime.shutdown` remain internal handlers but are unavailable to the
browser principal. The separate health principal is token-authenticated and
status-only. `/healthz` contains only the static manifest proof and is intended
for the local deployment probe.

The built TypeScript console is the sole supported browser client and opens its
WebSocket against the Tailscale Serve page's same HTTPS origin. Tailnet policy
must separately restrict TCP `443` on the node to the intended operator. Direct
tailnet/wildcard binding, public reverse proxies, and Tailscale Funnel are not
supported.

### Runtime toggles
- `ENGINE_START_PAUSED`
  - defaults to paused when unset or blank.
  - strict boolean values are `1`, `true`, `yes`, `on`, `0`, `false`, `no`,
    or `off` (case-insensitive).
  - a true value latches the same startup pause used by `v1.runtime.pause`; the
    process still completes hydration, reconciliation, scheduler activation,
    and worker startup, then publishes `PAUSED` instead of `RUNNING`.
  - set an explicit false value to opt into entering `RUNNING` automatically
    after startup readiness completes.
  - `scripts/deploy_runtime.sh` rejects an explicit false value; supported
    deployment always reaches stable `PAUSED` before operator review.
  - an invalid nonempty value aborts before the dashboard is exposed.

- `DEPLOYMENT_HEALTHCHECK_URL`
  - loopback operator WebSocket URL used only by deployment automation; the
    probe supplies `OPERATOR_INTERNAL_HEALTH_TOKEN` and sends a correlated,
    status-only `v1.runtime.status` JSON-RPC request.
  - defaults to `ws://127.0.0.1:${DASHBOARD_SERVER_PORT:-8765}`.

- `DEPLOYMENT_CONSOLE_HEALTHCHECK_URL`
  - built-console HTTP health URL used only by deployment automation.
  - defaults to
    `http://127.0.0.1:${DASHBOARD_SERVER_PORT:-8765}/healthz`.

- `DEPLOYMENT_HEALTH_TIMEOUT_SECONDS`
  - finite positive time allowed for startup to reach stable `PAUSED` health.
  - defaults to `60`.

- `OPERATOR_ACCESS_SETUP`
  - setup-only mode: `auto` (default), `required`, or `skip`.
  - `auto` configures access when an online Tailscale CLI is available;
    `required` fails otherwise; `skip` is for isolated development only.

- `OPERATOR_TAILSCALE_LOGIN`
  - setup-only override for the one allowed operator login; default is the
    Tailscale owner login reported for this node.

- `MARKET_METRICS_WINDOWS`
  - controls metrics window preset in `business/market_metrics.py`.
  - supported: `standard` (default), `fibonacci`.

### External test toggles
- `COINBASE_USE_SANDBOX` (external-test opt-in assertion; does not change
  production runtime routing or configure the test SDK base URL)
- `COINBASE_ENABLE_WEBSOCKET_EXTERNAL` (opt-in live websocket smoke)
- `COINBASE_SANDBOX_URL` (recorded in external fixtures but not passed to the
  current RESTClient constructor; it is not proof of sandbox routing)

## 2) File-Based Configuration

### Operator console toolchain and assets

- `.node-version` pins Node.js `26.14.0`; `package.json` pins npm `11.21.3`
  and every direct frontend dependency exactly.
- `setup.sh` invokes `scripts/bootstrap_node_toolchain.sh` before the frontend
  bootstrap. An already-exact toolchain is reused; otherwise the helper
  verifies tracked Linux archive checksums and installs under the ignored
  `.local/node-toolchain/` without sudo. `COINBASE_NODE_TOOLCHAIN_DIR` may
  select another user-owned location and must be retained for later frontend
  commands when overridden.
- `package-lock.json` is committed. Setup and validation install it with
  `npm ci --ignore-scripts`; unpinned resolution is not a deployment path.
- `scripts/operator_console.sh` discovers that project-local installation and
  remains the single npm setup, validation/build, and deployment-verification
  entrypoint.
- `operator_api/schema.json` is the only wire-schema source.
  `scripts/generate_operator_types.mjs` compiles its ordinary method/result/
  notification maps twice, proves byte-identical output, and compares the
  tracked declaration at
  `operator_console/src/protocol/generated/operator-api.ts`.
- TypeScript source/configuration, generated declarations, and the lockfile are
  tracked. `node_modules/` and reproducible `dist/operator-console/` output are
  ignored and rebuilt.

### `products.json`
Primary product catalog and metadata source.

Contains:
- `spot`: exact spot execution product IDs exposed to operator order creation
- `derivatives`: exact derivative execution product IDs exposed to operator
  order creation
- `default_spot_product_id`: initial spot selection for operator order creation;
  it must name a configured `spot` product
- `ticker_to_trading`: exceptional public ticker source ID to exact configured
  execution product ID mapping. Absence means identity routing.
- `metadata`: per-product increments/min sizes/type data. Metadata may carry
  API-style `type`; `ProductConfiguration.local_products()` normalizes this
  into canonical `product_type` values for cached-startup consumers.

`load_product_configuration()` copies these fields into one immutable
`ProductConfiguration` and validates one direct source per target, configured
targets, disjoint execution/source aliases, unique product lists, and the spot
default. `main.py` fetches the union of execution and public-source products,
prefers that validated live catalog, falls back only to a complete enabled
cached snapshot, and installs one union snapshot in the shared
`core.orderbook.OrderBook`. A live missing/disabled required product aborts
startup; the runtime never silently substitutes USD and USDC instruments.
Successful startup refresh atomically updates metadata while preserving the
configured execution lists, route map, and default. Persisted metadata always
uses the canonical execution-then-public catalog order, independent of the
input mapping's insertion order. Operator catalog entries contain execution
products only.

### `pyproject.toml`
Project/package metadata and package inclusion list.

## 3) Runtime Subscription Configuration

Defined in `configuration.py::Subscription` and built from the immutable
`ProductConfiguration`:
- `private_product_ids = derivatives_product_ids + spot_product_ids` (exact
  execution instruments)
- `public_product_ids` contains the configured ticker source for each execution
  product, using identity when no mapping exists
- `public_channels = [heartbeats, ticker]`
- `private_channels = [heartbeats, user, futures_balance_summary]`
- `channels`: compatibility/read-only deduplicated union of the two role lists

The role lists are authoritative for production transport ownership:
`websocket_thread_maximum` applies only to the public component, while all
private channels share exactly one engine-owned `WSUserClient` and one ordered
reducer queue. Production composition passes each role explicitly; the engine
does not infer roles from the union.

## 4) Core Constants and Defaults

### `core/constants.py`
Key values:
- `DEFAULT_MAX_ORDER_REPLACEMENT = 1`
- order side/position mappings (`ORDER_SIDE_SWITCH`, `ORDER_POSITION_SIDE`, `ORDER_DIRECTION`)
- derivatives fee constants and helper:
  - `get_derivatives_per_side_fee(product_id)`
  - BIP/default all-in fixed cost: `$0.12` per contract side (`$0.10`
    venue + `$0.01` clearing + one `$0.01` regulatory/NFA charge)
  - full-size BTI/ETI/SLC/XRL: unchanged legacy `$0.27` per contract side,
    explicitly isolated from the BIP/default component calculation

The fixed fee is runtime calculation configuration, not persisted fee truth.
Changing it requires a process restart to rebuild OrderBook price offsets; it
does not require or authorize a database correction/backfill. Historical fill
fees remain the exchange-reported values already stored by the fill pipeline.

### `calculation/fee_manager.py`
Adaptive fee telemetry defaults:
- conservative default maker/taker rates before first refresh
- product-type multipliers
- volume and margin regime factor clamps
- hourly refresh cadence
- separate immutable caches for filtered `SPOT/CBE` and
  `FUTURE/EXPIRING/FCM` transaction summaries
- partial refresh isolation: a failed product-type request retains only that
  cache's last-known-good/default snapshot
- public inspection through `get_fee_schedule_snapshot(product_id)`,
  `get_profit_validation_fee_quote(product_id, post_only, product_type=None)`, and
  `get_fee_info(product_id)`

The live source endpoint is
`GET /api/v3/brokerage/transaction_summary`. Futures snapshots require
`has_cost_plus_commission=true`. Maker pricing is selected only for
`post_only=True`; all other orders are modeled as taker. Maker schedule rates
may be finite and signed, while taker rates must remain finite and
nonnegative. Fee quotes preserve the raw signed exchange rate for telemetry,
but profitability floors the prospective base at zero before applying product
and regime cushions. No unrealized maker rebate offsets percentage or fixed
futures costs. Quotes report the selected source, pricing tier, cost-plus flag,
and exchange/validation rates from one atomic snapshot. A valid explicit
product-type hint takes precedence when a profitability check has no canonical
exchange product id.

### `business/market_metrics.py`
Window presets:
- `STANDARD_WINDOWS_MINUTES`
- `FIBONACCI_WINDOWS_MINUTES`

`main.py` constructs the tracker explicitly and injects its snapshot reader
into the dashboard. There is no process-global tracker or recorder selector.

## 5) Per-Order Configuration Payloads

Many important behaviors are configured per order, not globally.

### Parent order config (`order_parent` row)
- `target_movement`
- `target_movement_type`
- `max_order_replacement`

### Stealth order config (`stealth_orders` row)
- `reveal_condition_json`
- `sizing_strategy_json`
- `anchor_repricing_policy_json`
- `anchor_repricing_state_json` (placement/rearm/intent state; not operator policy)
- `reveal_pricing_policy` (persisted column, default `configured_limit`)
- `follow_up_reveal_direction` (persisted column, default `opposite`)

For new single, span, or import originations, the shared creation-policy
boundary admits price/time-delay/spread reveal conditions and fixed/tranche
sizing. Cumulative-volume, product-ratio, composite, and adaptive shapes remain
readable for persisted historical rows and backup compatibility but are
rejected before new persistence. This is a runtime policy boundary, not an
environment toggle.

Distance-based cancel/re-entry and same-side hidden-order retreat policies are
absent from this checkout.

Do not introduce duplicate global settings when a per-order canonical field already exists.

## 6) Product Precision and Size Rules

- Exchange-bound price enforcement uses
  `calculation/price_validation.py::normalize_price_for_product`; it uses
  `calculation/formatter.py::quantize_to_increment` internally.
- Size validation uses `calculation/size_validation.py::validate_and_quantize_size`.
- Product increments/min sizes come from the shared `OrderBook` catalog: live
  Coinbase metadata when startup/refresh succeeds, otherwise the cached
  `products.json` snapshot.
- Spot ticker/trading mappings must point directly to configured, live
  execution products. A source alias is market evidence only and cannot be
  submitted through `ExecutionCore` as an order product.
- The configured BTC spot products are `BTC-USDC` and `BTC-USD`, with
  `BTC-USDC` as the operator default. Both are exact choices; there is no
  automatic fallback or suffix-based routing.
- CDE product IDs remain identity-routed. Funding/collateral currency is
  account state and is not represented by `ticker_to_trading`.

## 7) Operational Commands (Linux/Bash)

```bash
# Required complete local non-external gate for every non-agent-file change
./scripts/run_tests.sh

# Automated clean-worktree release gate
./scripts/validate_release.sh

# Deployment-only exact reference-host performance gate. This uses only the
# isolated test database and is already composed by deploy_runtime.sh.
./scripts/run_performance_gate.sh

# Fresh database-only preparation after setting all COINBASE_DB_* values
./scripts/bootstrap_runtime_database.sh

# Existing populated database-only preparation
DEPLOYMENT_DATABASE_MODE=existing \
    ./scripts/bootstrap_runtime_database.sh

# Fresh complete foreground deployment after setting DB/API variables
./scripts/deploy_runtime.sh

# Existing populated complete foreground deployment
DEPLOYMENT_DATABASE_MODE=existing ./scripts/deploy_runtime.sh

# The launcher is single-instance per OS user. Its external flock supervisor
# retains the deployment lock while closing the descriptor in all deployment
# descendants, including the isolated test PostgreSQL daemon and runtime.

# Configure or verify the retained private HTTPS/WSS route
OPERATOR_TAILSCALE_LOGIN=operator@example.com \
    ./scripts/configure_operator_access.sh
./scripts/configure_operator_access.sh --check

# Manual runtime launch only: load the same generated access contract used by
# deployment. The host remains exactly 127.0.0.1.
source .local/operator-access.env
export OPERATOR_INTERNAL_HEALTH_TOKEN="$(
    ./.venv/bin/python3.14 -c 'import secrets; print(secrets.token_urlsafe(32))'
)"
./.venv/bin/python3.14 -m main

# Use fibonacci metrics windows (optional)
export MARKET_METRICS_WINDOWS=fibonacci
./.venv/bin/python3.14 -m main

# Provision and verify the isolated test database endpoint and schema
./scripts/test_database.sh start
COINBASE_DB_HOST=127.0.0.1 COINBASE_DB_PORT=9876 \
COINBASE_DB_NAME=postgres COINBASE_DB_USER=postgres \
COINBASE_DB_PASSWORD=postgres ./.venv/bin/python3.14 -m database.schema
./scripts/test_database.sh status

# Authenticated read-only current fee schedules (explicit configured contexts)
./.venv/bin/python3.14 -m genai_tools.check_live_fee_tier \
  --spot-product-id BTC-USD \
  --future-product-id BIP-20DEC30-CDE

# Authenticated read-only historical fee evidence (exchange ID lookup only)
./.venv/bin/python3.14 -m genai_tools.lookup_order_fees \
  --exchange-order-id <order_id> \
  --expected-product-id BTC-USD \
  --expected-client-order-id <client_order_id>
```

## 8) Configuration Anti-Patterns

- Do not hard-code product ids or precision in strategy code.
- Do not duplicate enums/constant values as plain strings in new paths.
- Do not add parallel fallback config paths that diverge from `products.json` + canonical constants.

---

Last reconciled with checkout: 2026-12-03
Dashboard listener and client endpoint reference updated: 2026-11-04
