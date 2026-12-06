# Change and Deployment Checklist

Reconciled on 2026-12-03. Automation covers deterministic checks and the
non-destructive launch path. It does not grant deployment authority, perform
code review, reset data, resume trading, or prove live Coinbase behavior.

## 1. Human review boundary

Before invoking automation:

1. Read `AGENTS.md`, `agent.md`, and task-relevant context routed by
   `ai-context.md`.
2. Review the canonical behavior path and its ID, flat-hierarchy, enum, and
   locking constraints.
3. Review the final diff, living documentation, and repository-graph evidence.
4. Commit the reviewed change. Deployment automation requires a clean worktree
   and never commits or pushes Git state.

## 2. Automated release validation

Run:

```bash
./scripts/validate_release.sh
```

The validator:

- reports branch, exact `HEAD`, and local upstream divergence;
- refuses tracked or untracked worktree changes;
- enforces the pinned Node/npm versions, installs the committed lockfile, and
  runs deterministic generation, lint, strict typecheck, frontend unit tests,
  the Vite production build, and production-asset verification through
  `scripts/operator_console.sh`;
- runs the complete local non-external suite through `scripts/run_tests.sh`;
- checks the repository graph without rebuilding or rewriting evidence;
- runs `git diff --check`; and
- proves the worktree remained clean after validation.

It does not run external tests, contact Coinbase, mutate the runtime database,
push commits, or deploy the engine.

## 3. Runtime deployment prerequisites

Install the exact Node.js version in `.node-version`, use the exact npm version
declared by `package.json`, and install the platform `libatomic` package needed
by the official Linux Node binary. No alternate Node/npm versions are accepted
by setup, validation, or deployment. The committed npm lockfile is the only
dependency resolution; deployment never runs the Vite development server.

Set all runtime database and Coinbase credential variables explicitly:

```bash
export COINBASE_DB_HOST="..."
export COINBASE_DB_PORT="..."
export COINBASE_DB_NAME="..."
export COINBASE_DB_USER="..."
export COINBASE_DB_PASSWORD="..."
export COINBASE_API_KEY="..."
export COINBASE_API_SECRET="..."
# Set only for a populated canonical restart; omission selects fresh mode.
# export DEPLOYMENT_DATABASE_MODE="existing"
```

`DEPLOYMENT_DATABASE_MODE` defaults to exact `fresh`. In that mode, required
runtime tables may be absent or already provisioned for a retry, but every
existing runtime table must contain zero rows. Exact `existing` is the only
populated-state mode: it requires every canonical table and nonempty trading
state, and the bootstrap fails if any required-table row count changes.
`market_candle_1m` and `market_tick` are the only additional public tables
allowed in either mode; their telemetry rows may be preserved. Unknown public
tables fail closed.

The required set includes the non-cascading `stealth_lifecycle_outbox` and its
delivery metadata. Runtime lifecycle producers atomically enqueue immutable
transition evidence with canonical state, and the delivery worker projects it
after commit. The former synchronous fail-soft lifecycle producer is retired.
Bootstrap also removes legacy canonical cascade constraints from lifecycle
history and eligible snapshots so ordinary guarded cleanup retains delivered
audit projections. Secondary reveal history remains best effort and cascading.

Supported deployment must run on the exact reference-host class recorded in
`scripts/performance_budgets.json`: Python 3.14.8, x86_64 Linux with the
recorded kernel prefix, four visible CPUs, and the recorded CPU model. A host
mismatch fails the performance preflight; there is no automatic retry or
portable budget fallback. The isolated test PostgreSQL instance must be
available on loopback port `9876` for this preflight.

Reconciliation has no runtime bypass. Deployment always sets
`ENGINE_START_PAUSED=true`. Setup must have generated
`.local/operator-access.env` through `scripts/configure_operator_access.sh`.
That file fixes `DASHBOARD_SERVER_HOST=127.0.0.1`, the private Tailscale Serve
origin, and the allowed operator login. Deployment sources it and rejects
missing or inconsistent Serve state or any configured Tailscale Funnel.
The first setup may request `sudo` once to assign the current Linux account as
Tailscale's persistent operator; setup refuses to replace another operator.

## 4. Automated runtime deployment

Run the foreground deployment entry point:

```bash
# New empty trading database
./scripts/deploy_runtime.sh

# Complete populated canonical trading database
DEPLOYMENT_DATABASE_MODE=existing ./scripts/deploy_runtime.sh
```

The launcher:

1. prevents overlapping deployment launchers and refuses an already responding
   engine dashboard;
2. requires the setup-generated operator access file, verifies the persistent
   Tailscale Serve-to-loopback route, rejects Funnel, and creates an ephemeral
   status-only health credential;
3. runs `scripts/validate_release.sh`;
4. runs `scripts/run_performance_gate.sh`, which removes API/runtime-database
   variables from its children, runs each exact exchange-free baseline once
   against the isolated test-database contract, retains one bounded latest
   evidence set, and fails without retry on host, workload, correctness,
   resource, or fixed p95 budget drift;
5. verifies the existing production console build again through the canonical
   frontend entry point, without resolving a second dependency graph;
6. runs `scripts/bootstrap_runtime_database.sh`, which requires every
   `COINBASE_DB_*` value, verifies connected database/user identity, enforces
   the selected fresh/existing state contract, applies `database.schema`, and
   verifies all required tables plus exact existing-mode row-count
   preservation;
7. starts the single canonical runtime entry point, `python -m main`, with
   startup admission paused;
8. requires unresolved stealth placement attempts to reconcile against fully
   paginated Coinbase order history before stealth hydration; incomplete or
   contradictory evidence fails startup closed;
9. polls credentialed `v1.runtime.status` until it proves `PAUSED`, admission
   closed, no stop in
   progress, no pending startup-pause transition, zero in-flight work, the
   lifecycle delivery worker running with available storage, and zero
   quarantined lifecycle rows; and
10. requires `/healthz` on the same operator listener to prove the expected
   production manifest digest and asset count; and
11. remains attached to the engine process and forwards launcher termination to
   the engine's graceful signal path.

The default local health endpoints are `ws://127.0.0.1:8765` and
`http://127.0.0.1:8765/healthz`. Override them when listener or proxy routing
differs:

```bash
export DEPLOYMENT_HEALTHCHECK_URL="ws://127.0.0.1:9000"
export DEPLOYMENT_CONSOLE_HEALTHCHECK_URL="http://127.0.0.1:9000/healthz"
export DEPLOYMENT_HEALTH_TIMEOUT_SECONDS="90"
./scripts/deploy_runtime.sh
```

The launcher deliberately does not daemonize. Run it under systemd, a container
runtime, or another foreground-process supervisor for a durable deployment.
Operators do not browse these loopback endpoints. They use the exact private
`https://...ts.net/` origin printed by
`scripts/configure_operator_access.sh --check` from a tailnet-connected browser
signed in as the allowed login. Tailnet policy must grant that operator TCP
`443` to this node and deny unintended identities.

For database preparation without launching the engine, use:

```bash
./scripts/bootstrap_runtime_database.sh
```

## 5. Explicitly manual or excluded actions

- `__dangerous_delete_all_tables__.py` is an operator-only destructive reset
  utility. It is never called by deployment automation.
- Resuming from `PAUSED` remains an explicit operator action through the
  existing runtime-admin API/UI after reconciliation evidence is reviewed.
- External or live validation requires separate authorization and verified
  account/routing scope; follow `docs/EXTERNAL_TESTING_RUNBOOK.md`.
- Git commit, push, rollback, database provisioning, DNS/TLS, and service-unit
  installation remain outside these scripts.
- Authenticated candle backfill is not part of normal deployment. It remains a
  bounded, scope-disclosing, best-effort post-recreation step of the
  operator-only destructive reset workflow. Incomplete optional history is
  reported without changing successful required-schema recreation into reset
  failure.

Focused pytest selections require an explicit user request. The automated
release validator always runs the complete local non-external suite.
