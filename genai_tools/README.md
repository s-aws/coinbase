# GenAI Tools Directory

## Purpose

This directory contains debugging and utility source created to understand
system state during investigation and debugging.

Reviewed source is tracked so changes to investigative methods are visible and
revertible. Generated output, browser profiles, database/schema dumps, test
temporary files, captured account data, and credential helpers are ignored.

**Key Point**: These are not production code or design authority. A tracked
file may be historical, stale, destructive, or capable of live exchange or
database mutation. Read the specific file before running it; being tracked is
not approval to execute it.

## When to Create Tools Here

Create debugging tools in this directory when you need to:
- Inspect database state
- Trace data through the system
- Monitor WebSocket messages
- Verify calculations and math
- Check condition evaluation logic
- Validate data integrity

## Current investigation pattern

Status reviewed 2026-11-30. The Linux runtime uses PostgreSQL, not a local
SQLite `coinbase.db` file. Build read-only probes around
`database.database.PostgresDB`, disclose the sanitized database/identifier
scope before connecting, and use the existing cursor/transaction lock. Run
package-aware tools from the repository root with `python -m genai_tools...` so
they do not mutate `sys.path`.

Use narrowly scoped SELECT queries, internal `client_order_id` ownership, and
exact exchange IDs only for exchange evidence. Avoid printing credentials or
captured account data into versioned files. Read the named script before any
execution; the user's authorized scope controls whether a live/DB action may run.

## Source lifecycle

1. Create a focused `debug_<topic>.py` or inspect one relevant existing script.
2. Gather the minimum evidence needed under existing locks and safety boundaries.
3. Record conclusions in comments, current docs, or handoff evidence.
4. Retain/version reusable reviewed source; delete disposable probes.
5. Keep dumps, logs, captured data, credentials, browser profiles, and generated
   output ignored. Never productionize a tool directly from this directory.

## Safety review status

Operator Toolbox Safety Stages 1 and 2 removed 64 tracked mutation paths,
import-active database probes, hard-coded incident diagnostics, obsolete or
uncollected manual tests, broad account dumps, redundant reports, and broken or
orphaned utilities. Their exact, disjoint absence sets are frozen in the
regression suite. Git history remains the archive; do not restore one as a
shortcut around the current Execution Core, persistence, identifier, lock, or
test-isolation boundaries.

Stage 3B retired the superseded ticker probe, the tool that claimed lead/lag
measurement without Coinbase input, and the unused legacy ladder generator
along with its historical version-1 artifacts. Stage 3C replaces four
overlapping PostgreSQL probes with one explicit-target lifecycle audit. Four
Python tools remain as reviewed-retained Stage 3 tools. Their static
capabilities, target categories, supported callers, empty observable debt, and
full source digests are recorded in
[`tool_capabilities.json`](tool_capabilities.json) under the enumerated
[`tool_capabilities.schema.json`](tool_capabilities.schema.json) contract.
The regression suite requires exact agreement between that manifest and the
tracked Python inventory, so a source change requires explicit capability/debt
review. Stage 3D hardens both authenticated fee candidates: imports are inert,
scope disclosure precedes authenticated-client construction, output is
allowlisted, and only public adapter methods are used.
Stage 3E hardens the retained reset-owned candle backfill: imports are inert,
scope disclosure precedes every database connection and Coinbase request,
inputs and total request count are bounded, response rows are validated before
exact-decimal persistence, and incomplete standalone work exits nonzero. The
destructive reset reports but deliberately ignores that optional-history
status after required-schema recreation succeeds.

Stage 3F finalizes schema version 2. Aggregate and per-tool pre-side-effect
scope disclosure are mandatory, every retained record is reviewed-retained,
and observable debt is structurally empty. The only runtime enforcement
claimed is target disclosure before external database or Coinbase effects;
execution authority remains ungranted and the manifest remains static
governance rather than credential isolation, target verification, or a
sandbox.

`audit_order_lifecycle.py` requires one client or exchange identifier, prints
its sanitized database and query scope before connecting, and performs one
repeatable-read/read-only transaction. Market evidence is matched against the
execution product recorded with each tick while preserving the public source;
legacy rows without that additive identity remain source-identity observations.
It is still not approved merely because it is tracked. Example, after separate
operator authorization:

```bash
./.venv/bin/python3.14 -m genai_tools.audit_order_lifecycle \
  --client-order-id <client_order_id>
```

This metadata is source governance only. It does not import a tool, inspect a
runtime target, isolate credentials, sandbox execution, or grant operator
authorization. The lifecycle audit, both fee diagnostics, and candle backfill
enforce their own pre-side-effect scope-disclosure boundaries under the final
contract in
[`OPERATOR_TOOLBOX_SAFETY.md`](../genai_data/design_specs/OPERATOR_TOOLBOX_SAFETY.md).
Presence in this directory still grants no execution authority.

After separate operator authorization, preview the default 24-completed-hour
configured-product plan without contacting Coinbase or PostgreSQL:

```bash
./.venv/bin/python3.14 -m genai_tools.backfill_candles --dry-run
```

Execution uses the authenticated Get Product Candles adapter and may create or
widen `market_candle_1m` before idempotent per-chunk upserts. The fixed request
ceiling is 1,000. Output contains only sanitized failure types/codes; raw
Coinbase responses and exception text are not emitted. The table is optional
archival telemetry retained for future analysis and has no current runtime
reader. With no explicit `--products`, the plan uses configured public market
source IDs; explicit CLI values remain the operator's exact requested scope.

The fee tools intentionally answer different questions. After separate
operator authorization, inspect the current configured schedules with exactly
one synchronous two-request `FeeManager` refresh:

```bash
./.venv/bin/python3.14 -m genai_tools.check_live_fee_tier \
  --spot-product-id <configured_spot_product_id> \
  --future-product-id <configured_future_product_id>
```

Audit actual fills and commission for one historical exchange order with full
bounded pagination:

```bash
./.venv/bin/python3.14 -m genai_tools.lookup_order_fees \
  --exchange-order-id <order_id> \
  --expected-product-id <product_id> \
  --expected-client-order-id <client_order_id>
```

The client-order assertion is optional and is never used as an exchange lookup
key. Both commands write the sanitized request scope to stderr before creating
the REST client and emit one allowlisted JSON report on stdout. Exit status 0
means complete evidence, 1 means incomplete/conflicting/REST evidence, and 2
means invalid invocation or configuration. Neither command repairs state.

Retain current, reusable tool guidance only. Living navigation is
[genai_data/README.md](../genai_data/README.md); investigation policy is
[DEBUGGING_STRATEGY.md](../genai_data/DEBUGGING_STRATEGY.md).
