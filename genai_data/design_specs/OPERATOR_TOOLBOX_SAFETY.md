# Operator Toolbox Safety

## Status and Authority

- Status: `ACCEPTED`
- Implemented stage: Stage 1, retirement of 32 high-risk operator tools.
- Approval: the operator approved Stage 1 implementation on 2026-11-29.
- Later stages in this specification remain planned and require separate
  implementation approval.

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
6. A regression absence sentinel prevents the exact Stage 1 tools from being
   silently restored.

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

## Acceptance Criteria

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

## Planned Later Stages — Not Active

- Stage 2: remove the remaining unsupported historical probes, manual tests,
  broken utilities, broad dumps, and redundant reports.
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
