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

Status reviewed 2026-10-09. The runtime uses PostgreSQL, not a local SQLite
`coinbase.db` file. Build read-only probes around `database.database.PostgresDB`
and inspect the target identity before querying account or order state. In this
Windows/WSL workspace, set Windows environment variables in the process that
actually launches Windows Python; do not rely on Bash inline overrides crossing
that boundary.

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
along with its historical version-1 artifacts. Seven Python tools remain as
Stage 3 candidates. Their reviewed static
capabilities, target categories, supported callers, observable debt, and full
source digests are recorded in
[`tool_capabilities.json`](tool_capabilities.json) under the enumerated
[`tool_capabilities.schema.json`](tool_capabilities.schema.json) contract.
The regression suite requires exact agreement between that manifest and the
tracked Python inventory, so a source change requires explicit capability/debt
review.

This metadata is source governance only. It does not import a tool, inspect the
runtime database target, isolate credentials, enforce pre-side-effect target
disclosure, sandbox execution, or grant operator authorization. The retained
tools are not thereby hardened or guaranteed current. Consolidation and
hardening remain separately gated in
[`OPERATOR_TOOLBOX_SAFETY.md`](../genai_data/design_specs/OPERATOR_TOOLBOX_SAFETY.md).
Presence in this directory still grants no execution authority.

Retain current, reusable tool guidance only. Living navigation is
[genai_data/README.md](../genai_data/README.md); investigation policy is
[DEBUGGING_STRATEGY.md](../genai_data/DEBUGGING_STRATEGY.md).
