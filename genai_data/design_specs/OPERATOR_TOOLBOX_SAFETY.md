# Operator Toolbox Safety

## Status and Authority

- Status: `ACCEPTED`
- Implemented stages: Stage 1 retirement of 32 high-risk operator tools and
  Stage 2 retirement of the corrected 32-file unsupported-tool boundary.
- Approval: the operator approved Stage 1 and the separately reviewed Stage 2
  implementation boundaries on 2026-11-29.
- Stage 3 remains planned and requires separate implementation approval.

This specification records the reviewed safety boundary for tracked source in
`genai_tools/`. Current source and tests remain the evidence for implemented
behavior. The directory remains an opt-in investigation toolbox, never runtime
or design authority.

## Problem

The tracked toolbox accumulated live database and exchange mutation paths,
hard-coded operational identifiers, obsolete replacement-budget assumptions,
manual tests that bypass pytest database isolation, and utilities whose imports
no longer exist. The warning in `genai_tools/README.md` makes execution
operator-controlled, but it does not make misleading or import-active source
safe to retain.

The reviewed inventory found 75 tracked entries: 73 Python files, one README,
and one PowerShell script. Twenty-seven Python files lack a main guard, six
contain hard-coded UUID-shaped operational identifiers, and the high-risk set
includes direct or indirect database writes plus one direct Coinbase placement
path outside the Execution Core.

## Decisions

1. Git history is the archive. A dangerous or disposable tool is deleted from
   the working tree rather than moved into another runnable directory.
2. No deleted mutation tool receives a replacement command in this stage.
3. No tool is executed to validate or retire it.
4. Supported runtime, schema, database data, exchange state, deployment,
   bootstrap, reset, UI, and API behavior remain unchanged.
5. `genai_tools/backfill_candles.py` remains because the operator-only reset
   flow intentionally invokes it after canonical schema recreation.
6. Regression absence sentinels prevent the exact Stage 1 and Stage 2 tools
   from being silently restored.

## Stage 1: Approved High-Risk Retirement

Stage 1 deletes exactly these files.

### Mutation, DDL, and parallel-placement paths

- `backfill_orphaned_reveal_placements.py`
- `bump_low_target_movement.py`
- `execute_usdc_min_quote_buys.py`
- `fix_replacement_counts.py`
- `fix_stealth_root_status.py`
- `test_direction_enum_after.py`
- `test_direction_enum_before.py`
- `test_enum_opportunities_after.py`
- `test_enum_opportunities_before.py`
- `test_event_stream_hook_integration.py`
- `test_replacement_fix.py`
- `test_reveal_event_upsert_fix.py`
- `test_schema_migration_fix.py`
- `test_stealth_event_stream_hooks.py`
- `test_stealth_follow_up.py`
- `test_stealth_target_movement.py`
- `update_stealth_parent_child.py`
- `verify_schema_migration.py`

### Case-specific or contract-invalid diagnostics

- `_inspect_unexpected_fills.py`
- `audit_69e69467.py`
- `audit_parent_514563cc.py`
- `audit_stuck_stealth_orders.py`
- `debug_max_order_replacement.py`
- `debug_replacement_counts.py`
- `debug_zero_replacement.py`
- `inspect_stealth_4b6d.py`
- `scan_id_across_tables.py`
- `test_max_order_replacement_fix.py`
- `verify_db_values.py`

### Unsafe infrastructure remnants

- `check_target_movement_db.py`
- `disable_cursor_lock_conftest.py`
- `sync_test_db.ps1`

The invalid replacement-count tools counted every flat child as consumed
cancellation capacity. The current contract consumes and increments that
capacity only for cancelled follow-up origination; filled children and other
flat execution units do not make child count a replacement counter.

The direct minimum-USDC purchase tool generated a `client_order_id` but called
Coinbase directly. Confirmation text and spend limits did not make it a valid
project command path: it bypassed Execution Core admission, authoritative
placement ownership, local atomic persistence, and normal lifecycle recovery.

## Stage 1 Blast Radius

- Runtime and supported entrypoints: no change. No production caller references
  any Stage 1 file.
- Identifiers: no new identifier behavior. Removing the direct placement tool
  eliminates a path that could create exchange orders outside canonical local
  ownership.
- Concurrency and locks: no runtime change. The temporary lock-bypass helper is
  removed without changing the database lock implementation.
- Transactions and existing data: no schema, migration, query, or data change;
  none of the retired tools is run.
- Failure, retry, recovery, and reconciliation: no supported behavior change.
- UI, API, CLI, and protocol: no change and no replacement CLI.
- Deployment, bootstrap, and reset: no change. Candle backfill and destructive
  reset recreation remain intact.
- Tests: add one source-only regression sentinel; the removed manual scripts
  were outside the collected suite and bypassed its isolation contract.
- Documentation and graph: reconcile living toolbox guidance, checklist state,
  test inventory, and generated graph evidence.

## Stage 1 Acceptance Criteria

1. All 32 Stage 1 paths are absent.
2. A regression test names and freezes that exact absence set.
3. No supported caller, runtime module, deployment script, bootstrap script,
   reset path, or collected test loses an import.
4. `genai_tools/backfill_candles.py`, `check_live_fee_tier.py`, and
   `generate_order_ladder.py` retain their existing documented/tested roles.
5. The complete local non-external suite, diff check, and repository graph
   build/check pass.
6. The change is committed once with a single-line task summary and is not
   pushed.

## Stage 2: Approved Unsupported-Tool Retirement

The focused re-review proved that the earlier 31-file estimate omitted one
orphaned purchase-planning utility. Stage 2 therefore deletes exactly 32 files.

### Import-active database and schema probes

- `_probe_all_dbs_schema.py`
- `_probe_schema.py`
- `_schema_dump.py`
- `analyze_placement_success.py`
- `analyze_revealed_orders.py`
- `audit_target_movement.py`
- `check_actual_placements.py`
- `check_all_stealth.py`
- `check_db.py`
- `check_parent_orders.py`
- `check_stealth_db.py`
- `inspect_conditions.py`
- `inspect_lifecycle.py`
- `inspect_reveal_condition.py`
- `inspect_reveal_history_schema.py`
- `inspect_stealth_statuses.py`
- `verify_enum_replacements.py`
- `verify_stealth_order_moves.py`

These modules connected to a database or imported runtime owners merely by
being imported. Several also contained fixed incident filters, Windows-only
working-directory assumptions, stale schema expectations, or broad unbounded
inspection behavior.

### Guarded but obsolete, redundant, broad, or uncollected tools

- `__exchange_order_forensic_audit__.py`
- `_fees_last_24h.py`
- `_fees_last_30d.py`
- `_volume_notional.py`
- `debug_futures_command_suite_serialization.py`
- `inspect_db_snapshot.py`
- `inspect_stealth_audit.py`
- `profile_repricing_loop.py`
- `test_fee_calculation_fix.py`
- `test_order_placement_hooks.py`
- `test_websocket_hooks.py`
- `tmp_db_inspect_storyboard.py`
- `websocket_hook_examples.py`

The manual `test_*.py` files lived outside pytest's configured `tests/`
collection root and therefore supplied no enforced coverage. The hook examples
also treated cumulative WebSocket observations as execution facts and offered
copyable side effects outside the current exact REST reconciliation contract.
The fee reports duplicated fixed windows while constructing authenticated
clients at module import, and the broad database reports printed account rows
without a required target.

### Corrected orphaned utility

- `calculate_usdc_min_buy_sum.py`

This utility emitted a purchase snapshot for a separate direct-buy command
retired in Stage 1. It has no supported caller or test, and its optional
credentialed P&L path calls the current REST-client constructor with an invalid
argument shape. Repairing it would retain an unowned purchase-planning surface
rather than remove unsupported history.

## Stage 2 Retained Candidates

Stage 2 leaves these ten Python tools plus `genai_tools/README.md` for the
separately gated Stage 3 review:

- `__order_lineage_timeline_audit__.py`
- `backfill_candles.py`
- `check_live_fee_tier.py`
- `generate_order_ladder.py`
- `inspect_order_id_correlation.py`
- `inspect_reveal_timing_correlation.py`
- `inspect_stealth_reveal_order.py`
- `lookup_order_fees.py`
- `measure_cross_venue_lead_lag.py`
- `probe_ticker_channel.py`

Retention is not execution approval or a correctness claim. Known Stage 3 debt
includes import-time REST construction, canonical submission-evidence mapping,
the stale `ticker_ticks` telemetry name, explicit database/network/write
capability declarations, and mandatory target/scope disclosure.

## Stage 2 Blast Radius

- Runtime and supported entrypoints: no change. No supported caller references
  any Stage 2 file.
- Identifiers: no runtime mapping changes. Deleting historical correlation
  source does not alter the canonical `order_id -> client_order_id` submission
  evidence rule.
- Concurrency and locks: no runtime change; no retired tool is imported or run.
- Transactions and existing data: no schema, migration, query, or data change.
- Failure, retry, recovery, and reconciliation: no supported behavior change.
- UI, API, CLI, and protocol: no change and no purchase or replacement command.
- Deployment, bootstrap, and reset: no change. The reset-owned candle backfill
  remains present.
- Tests: remove only uncollected manual source and add a separate exact Stage 2
  absence contract under the configured `tests/` root.
- Documentation and graph: reconcile the corrected count, retained inventory,
  checklist state, test inventory, and generated repository graph.

## Stage 2 Acceptance Criteria

1. All 32 approved Stage 2 paths are absent.
2. Stage 1 and Stage 2 absence sets are exact, disjoint, and regression-frozen.
3. No supported caller, runtime module, deployment script, bootstrap script,
   reset path, or collected test loses an import.
4. The ten retained candidates remain byte-for-byte unchanged in Stage 2.
5. The complete local non-external suite, diff check, and repository-graph
   build/check pass.
6. The change is committed once with a single-line task summary and is not
   pushed.

## Planned Later Stage — Not Active

- Stage 3: harden the retained reviewed tools with inert imports, explicit
  capability metadata, sanitized target/scope disclosure, and a static safety
  contract. Static analysis will freeze only observable capability debt; it
  will not be described as an execution sandbox or operator authorization.
- A future CLI or operator-console command path must cross the existing typed
  application boundary. This specification does not authorize one.

## Stage 1 Implementation Evidence

- The exact 32 approved paths are absent and frozen by
  `tests/regression/test_operator_toolbox_safety.py`.
- The complete local non-external suite passes with 1,962 tests, 17 skipped,
  and 11 external tests deselected.
- `git diff --check` passes.
- Repository-graph build/check reports 411 files, 8,936 symbols, 1,593 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- No toolbox script, database command, exchange command, deployment, reset, or
  Git push was executed.

## Stage 2 Implementation Evidence

- The exact 32 approved Stage 2 paths are absent, disjoint from the 32 Stage 1
  paths, and frozen by `tests/regression/test_operator_toolbox_safety.py`.
- The ten retained Python candidates remain unchanged in Stage 2.
- The complete local non-external suite passes with 1,963 tests, 17 skipped,
  and 11 external tests deselected.
- `git diff --check` passes.
- Repository-graph build/check reports 379 files, 8,741 symbols, 1,594 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- No toolbox script, database command, exchange command, deployment, reset, or
  Git push was executed.
