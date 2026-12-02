# Operator Toolbox Safety

## Status and Authority

- Status: `IMPLEMENTED`
- Implemented stages: Stage 1 retirement of 32 high-risk operator tools and
  Stage 2 retirement of the corrected 32-file unsupported-tool boundary, plus
  the Stage 3A static capability/debt contract, Stage 3B reduction from ten
  retained candidates to seven, and Stage 3C consolidation of four overlapping
  PostgreSQL probes into one hardened lifecycle audit, and Stage 3D hardening
  of the two authenticated fee diagnostics, plus Stage 3E hardening of the
  reset-owned candle backfill, and Stage 3F finalization of the version-2
  reviewed-retained, debt-free capability contract.
- Approval: the operator approved each separately reviewed Stage 1, Stage 2,
  Stage 3A, Stage 3B, and Stage 3C implementation boundary on 2026-11-29 and
  approved Stages 3D and 3E on 2026-11-30.
- Stage 3F approval and completion: after a focused final-contract audit, the
  operator approved Stage 3F implementation on 2026-12-02; the approved
  implementation and validation boundary is complete.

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

## Stage 3A: Approved Static Capability Contract

Stage 3A records the current retained boundary before any deletion,
consolidation, or hardening:

1. `genai_tools/tool_capabilities.schema.json` owns the enumerated capability,
   target-scope, review-state, execution-authority, and observable-debt
   vocabulary.
2. `genai_tools/tool_capabilities.json` covers exactly the ten retained Python
   entrypoints. Every entry records its full-source SHA-256 digest so any source
   change requires an intentional metadata review.
3. All ten entries remain `stage_3_candidate`; the manifest grants no execution
   authority and does not claim that runtime target disclosure is enforced.
4. The frozen capability baseline contains four PostgreSQL readers, one
   PostgreSQL DDL/write path, three authenticated REST readers, two WebSocket
   readers, one local-file reader/writer, and three background-thread users.
5. The frozen mechanical debt includes seven module-scope `sys.path`
   mutations and two module-scope runtime-settings/authenticated-client
   constructions. The manifest also records the reviewed tool-specific
   correctness, scope, raw-output, identifier-evidence, and parallel-path debt.
6. `backfill_candles.py` remains the sole declared PostgreSQL DDL/write tool and
   `__dangerous_delete_all_tables__.py` remains its sole supported caller.
7. Source-only regression analysis rejects undeclared inventory, changed source
   digests, missing main guards, known order-mutation call signatures, new
   literal direct SQL mutation, additional known indirect database mutation,
   and direct emission of credential identifiers.

This is governance evidence, not a sandbox. Static analysis cannot prove
dynamic dispatch, reflection, transitive side effects, runtime target identity,
or credential isolation. Digest review can force reconsideration when source
changes; it cannot prove that a reviewer classified every possible capability
correctly.

## Stage 3A Blast Radius

- Runtime and supported entrypoints: no behavior change; no tool is imported or
  executed by the contract.
- Identifiers: no mapping change. Existing noncanonical submission-evidence
  debt is recorded rather than legitimized.
- Concurrency and locks: no runtime change. Current background-thread
  capabilities are declared only.
- Transactions and existing data: no query, schema, migration, or data change.
  Candle backfill remains the sole declared write/DDL candidate.
- Failure, retry, recovery, and reconciliation: no behavior change.
- UI, API, CLI, and protocol: no change; no operator command is added.
- Deployment, bootstrap, and reset: no behavior change. The reset-owned
  best-effort candle-backfill call remains regression-frozen.
- Tests: extend the existing source-only toolbox contract without importing or
  executing a retained tool.
- Documentation and graph: add the manifest/schema as current tracked evidence
  and reconcile living navigation, test inventory, workflow state, and the
  generated repository graph.

## Stage 3A Acceptance Criteria

1. The schema is valid Draft 2020-12 JSON Schema and validates the manifest.
2. Manifest paths exactly equal the ten tracked Python tool paths; all source
   digests and main guards match.
3. Capability and debt mappings equal the reviewed baseline.
4. No known order-placement/cancellation call signature, literal direct SQL
   mutation, or additional known indirect database mutation is present, and
   credential identifiers are not directly emitted.
5. Candle backfill is the only declared PostgreSQL DDL/write path and the
   destructive reset still invokes it.
6. The complete local non-external suite, diff check, and repository-graph
   build/check pass.
7. The task is committed once with a single-line summary and is not pushed.

## Stage 3B: Approved Retention Correction

The focused re-review found two unowned network probes and one historical
offline strategy-file generator:

- `probe_ticker_channel.py` bypassed the canonical public-market-data component
  with a raw SDK client and supplied credentials to a public channel. Current
  runtime health and ticker processing already use the tested component.
- `measure_cross_venue_lead_lag.py` had no Coinbase midpoint input and therefore
  could not measure the lead/lag or Coinbase premium named by the tool. The
  tested cross-venue support libraries remain available without this
  unsupported entrypoint.
- `generate_order_ladder.py` provided distinct offline random/jitter expansion,
  but emitted legacy version-1 files with `stealth_order_id` and no Hotpoint
  field. The operator confirmed that this workflow is not currently used and
  that a future CLI should replace it through the typed Execution Core
  boundary.

Stage 3B deletes those three tools, the ladder's dedicated 15-test unit file,
and the four tracked templates plus generated output under `ui_order_span/`.
Git history remains their archive. The exact nine-path absence set is
regression-frozen separately from Stages 1 and 2.

The manifest and schema are reduced from ten candidates to seven. Unused
public-WebSocket, external-WebSocket, local-file, target-scope, and
tool-specific debt vocabulary is removed rather than retained as a second
historical archive. The current capability boundary contains four PostgreSQL
readers, one PostgreSQL DDL/write tool, three authenticated REST readers, and
one background-thread user. Module-scope `sys.path` mutation debt falls from
seven tools to six; both import-time authenticated-client constructions remain
for later hardening.

## Stage 3B Blast Radius

- Runtime and supported entrypoints: no change. None of the three tools has a
  runtime or supported operator caller.
- Identifiers: the deleted artifacts contain legacy generated
  `stealth_order_id` values. Runtime `client_order_id` ownership and exchange
  `order_id` handling are unchanged.
- Concurrency and locks: no runtime change. Two unsupported standalone
  background/network paths disappear.
- Transactions and existing data: no database query, schema, migration, data,
  or exchange command is run. Only the reviewed tracked files are deleted.
- Failure, retry, recovery, and reconciliation: no supported behavior change.
- UI, API, CLI, and protocol: at this toolbox stage,
  `ui_order_span_builder.html` and typed `v1.stealth.create_span` remained.
  The later Operator Console Stage 6B retired the page without changing the
  typed method. Version-1 backup import compatibility and canonical version-2
  export/import remain unchanged. No replacement CLI is added.
- Deployment, bootstrap, and reset: no change. Candle backfill remains the sole
  declared toolbox DDL/write path and its reset caller remains intact.
- Cross-venue scope: `market_intel/` and external-venue client libraries plus
  their unit coverage remain; only the misleading unsupported entrypoint is
  removed.
- Tests: remove 15 tests exclusive to the deleted generator and add one exact
  nine-path absence contract.
- Documentation and graph: reduce living inventory and static vocabulary,
  reconcile test navigation and workflow state, and regenerate the graph.

## Stage 3B Acceptance Criteria

1. All nine approved Stage 3B paths are absent and regression-frozen separately
   from Stage 1 and Stage 2.
2. The manifest exactly matches the seven retained Python tools, and the schema
   contains no vocabulary used only by retired tools.
3. Current span UI, version-1 import, version-2 export/import, cross-venue
   libraries, reset-owned candle backfill, and runtime source remain unchanged.
4. No tool, database command, exchange command, deployment, or reset is run.
5. The complete local non-external suite, diff check, and repository-graph
   build/check pass.
6. The task is committed once with a single-line summary and is not pushed.

## Stage 3C: Approved Lifecycle Audit Consolidation

The four retained PostgreSQL probes overlapped while encoding incompatible
contracts:

- `__order_lineage_timeline_audit__.py` defaulted to the latest row, recursively
  normalized invalid child-to-child linkage, inferred move type from free text,
  and exposed arbitrary event payloads.
- `inspect_order_id_correlation.py` allowed an unscoped account-wide report and
  treated reveal/lifecycle projections as ownership evidence instead of the
  canonical REST-submission event.
- `inspect_reveal_timing_correlation.py` allowed a broad latest-row report and
  referenced nonexistent `ticker_ticks` storage rather than optional
  `market_tick` telemetry.
- `inspect_stealth_reveal_order.py` required a target but emitted multiple
  unrestricted `SELECT *` result sets, including raw payload columns.

Stage 3C replaces all four with `audit_order_lifecycle.py`. The supported
module invocation requires exactly one `--client-order-id` or
`--exchange-order-id`; there is no latest-order, broad-limit, or ambiguous
stealth-ID mode. Exchange identity resolves only through `order_event_stream`
rows whose enum-backed type/channel are `order_submitted` and `rest_submit`.
Missing or multiply owned evidence fails closed.

Before connecting, the entrypoint discloses the sanitized database host, port,
name, user, requested identifier, transaction mode, optional market scope, and
report sections. All queries then share one existing `PostgresDB` cursor-lock
boundary whose first statement establishes a repeatable-read/read-only
transaction. The audit never creates optional telemetry storage and has no
database, exchange, runtime, or import-time side effect.

Flat lineage resolution performs one parent hop only. It reports missing roots,
linked root candidates, nested `order_parent`/`stealth_orders` rows, malformed
internal identifiers, and execution-owner disagreements instead of adopting or
repairing them. After ordinary stealth cleanup, retained
`execution_owner_client_order_id` values supply the logical audit identities;
an absent canonical stealth row is accepted as archived only when its latest
durable outbox projection is terminal. Missing nonterminal owners remain
errors. Current strategy configuration remains visible, but move and follow-up
classification comes from durable decision/move tables rather than free-text
reasons.

Output is JSON by default with an optional human rendering. Each section names
its evidence class: durable strategy membership/state, canonical submission
ownership, authoritative exact REST fills, durable reconciliation state,
provisional cumulative observations, durable terminal decisions/moves,
best-effort audit projections, and optional non-authoritative market context.
All SQL columns are allowlisted; raw exchange payloads, lifecycle context,
decision context, and arbitrary notes are excluded. `market_tick` correlation
is opt-in and never treated as execution or strategy authority.

The exact four-path retirement is frozen separately. The manifest contracts
from seven Python candidates to four, with one PostgreSQL reader replacing the
four former probes. The new audit has enforced runtime scope disclosure and no
accepted observable debt. Module-scope `sys.path` mutation debt falls from six
tools to two; remaining fee and candle debt stays separately gated.

## Stage 3C Blast Radius

- Runtime and supported entrypoints: no production import or caller changes.
  One reviewed operator module replaces four unsupported manual command names.
- Identifiers: runtime storage is unchanged. Audit-only exchange resolution now
  follows the canonical `order_id -> client_order_id` submission-evidence rule.
- Concurrency and locks: no runtime change. One short audit snapshot uses the
  existing serialized database cursor/transaction lock and takes no row lock.
- Transactions and existing data: no schema, migration, write, repair, or data
  compatibility change. The audit transaction is repeatable-read and read-only.
- Failure, retry, recovery, and reconciliation: no supported behavior changes.
  Findings describe evidence; they never trigger repair or runtime mutation.
- UI, API, CLI, and protocol: no supported operator protocol or future CLI is
  added. The tool remains an opt-in repository module.
- Deployment, bootstrap, and reset: unchanged. Candle backfill remains the sole
  declared database DDL/write tool and its reset caller remains intact.
- Market telemetry: persisted reveal context remains reported; `market_tick`
  lookup is optional, read-only, and clearly non-authoritative.
- Tests: add fake-cursor unit coverage and an exact four-path absence/static
  governance contract without opening a database or executing a tool.
- Documentation and graph: reconcile the reduced inventory, evidence contract,
  workflow state, test navigation, and generated repository graph.
- External state: no database target, exchange endpoint, deployment, reset, or
  Git push is invoked during implementation or validation.

## Stage 3C Acceptance Criteria

1. The four superseded probe paths are absent and regression-frozen separately
   from the Stage 1, Stage 2, and Stage 3B sets.
2. One module requires an explicit client or exchange identifier, discloses its
   sanitized scope before connection, and defaults to structured JSON.
3. The first database statement establishes one repeatable-read/read-only
   transaction; every query is target-scoped and field-allowlisted.
4. Exchange mapping uses only canonical REST-submission evidence, and flat
   hierarchy violations are reported without recursive normalization.
5. Exact, provisional, durable-decision, best-effort projection, and optional
   market evidence are visibly distinct; no raw/context payload is emitted.
6. The schema validates an exact four-entry manifest and the new audit's source
   digest, main guard, capabilities, disclosure, and empty debt match.
7. The complete local non-external suite, changed-Python compilation, diff
   check, and repository-graph build/check pass.
8. The task is committed once with a single-line summary and is not pushed.

## Stage 3D: Approved Authenticated Fee Diagnostics

The two retained fee tools answer different questions and therefore remain
separate one-shot modules:

- `check_live_fee_tier.py` observes the current filtered Coinbase fee
  schedules used by the production `FeeManager`. It requires one configured
  SPOT product and one configured FUTURE product as quote contexts, performs
  exactly one synchronous public `refresh_now()` call, and therefore issues
  exactly the canonical SPOT/CBE and FUTURE/EXPIRING/FCM transaction-summary
  reads. It never starts the periodic fee thread. The report contains only an
  allowlist of fee-tier/range fields, public immutable snapshots, public
  maker/taker quotes, and the selected future's fixed per-contract constant.
  A request failure, malformed response, or fallback schedule is incomplete
  evidence and returns nonzero.
- `lookup_order_fees.py` audits actual historical fill evidence for exactly one
  exchange-assigned `order_id` and required expected product. An optional
  expected `client_order_id` is an assertion only and is never sent as an
  exchange lookup key. The tool reads Get Order, exhausts public List Fills
  pagination with bounded page/cursor/duplicate checks, then reads Get Order
  again. Any identity conflict, changed order signature, missing/repeated
  cursor, conflicting duplicate, incomplete exact count/size/commission, or
  terminal settlement/hold contradiction fails closed.

Both modules are inert on import. Runtime settings and the authenticated public
adapter are constructed only inside `main()`, after required arguments are
validated and a sanitized read-only scope is printed. Output is allowlisted
JSON; account totals, raw orders/fills, credentials, and exception messages are
excluded. Expected validation/configuration failures return status 2 and
evidence/REST failures return status 1. Successful complete evidence returns
status 0.

Historical fill price, size, commission, and commission-component aggregation
uses `Decimal`. Decimal equality is numeric rather than formatting-sensitive.
The tool does not calculate generic notional or basis-point fees because that
would misrepresent product-specific futures semantics. An average-price
difference remains a visible warning because Coinbase may round its cumulative
field. Identical duplicate `entry_id` rows are ignored with a warning;
conflicting evidence under one `entry_id` is rejected.

This stage observes negative actual commission without reinterpreting it and
does not modify production fee acceptance. That evidence conflicted with the
then-current `FeeManager` non-negative parser and required a separate
profitability-model review.

The capability manifest continues to grant no execution authority. Both fee
tools retain only `coinbase_authenticated_rest_read`, move to enforced runtime
scope disclosure, and carry no accepted observable debt. Vocabulary used only
by their removed import-time, private-adapter, raw-output, fixed-target,
missing-fallback, and background-thread debt is deleted from the schema.

## Stage 3D Blast Radius

- Runtime and supported entrypoints: no production caller or behavior changes;
  both modules remain opt-in operator diagnostics.
- Identifiers: `client_order_id` remains internal identity. Only an explicit
  exchange `order_id` is used for Get Order/List Fills; the optional client ID
  can only reject mismatched evidence.
- Concurrency and locks: no production lock changes. The fee-schedule tool no
  longer creates a periodic background thread and performs one synchronous
  refresh.
- Transactions and existing data: no database connection, schema, migration,
  query, write, correction, or backfill.
- Exchange state: authenticated reads only; no placement, edit, cancellation,
  or other exchange mutation.
- Failure, retry, recovery, and reconciliation: no runtime changes. The order
  audit independently mirrors exact-fill evidence rules but cannot repair,
  reconcile, or trigger strategy effects.
- UI, API, CLI, and protocol: no supported application command or future CLI
  is added. These remain repository modules with JSON stdout and scope stderr.
- Deployment, bootstrap, reset, and candle backfill: unchanged.
- Tests: fake clients cover request shape, pagination, exact arithmetic,
  allowlists, disclosure ordering, identity assertions, evidence changes,
  sanitized failures, fallback rejection, and negative observed commission.
- External state: implementation and validation do not run either diagnostic,
  contact Coinbase, open a live database, deploy, reset, or push Git history.

## Stage 3D Acceptance Criteria

1. Both modules are import-inert, require explicit targets, disclose sanitized
   scope before client construction, and use only public adapter methods.
2. Current-schedule inspection makes exactly two filtered requests through one
   synchronous `FeeManager.refresh_now()` and starts no background worker.
3. Historical-order inspection brackets bounded complete pagination with two
   stable Get Order reads and uses only the exchange order ID for REST lookup.
4. Output is field-allowlisted and exact numeric aggregation uses `Decimal`;
   raw payloads, account totals, credentials, exception text, generic notional,
   and generic basis-point calculations are absent.
5. Incomplete, conflicting, fallback, or changed evidence returns nonzero and
   cannot mutate exchange, database, runtime, or strategy state.
6. The exact four-tool manifest validates; both fee records declare enforced
   disclosure, authenticated REST read only, empty debt, matching digests, no
   caller, and no execution authority.
7. Fake-client coverage and static governance contracts pass in the complete
   local non-external suite; changed Python compilation, diff check, and
   repository-graph build/check also pass.
8. The task is committed once with `Harden authenticated fee diagnostics` and
   is not pushed.

## Stage 3E: Approved Reset-Owned Candle Hardening

The retained candle path had no current reader after its experimental chart
consumer was retired, but the operator explicitly retained it as optional
future-analysis telemetry and as the default post-recreation reset step. Its
implementation still carried unsafe historical assumptions: unbounded or
non-finite lookbacks, an empty explicit-product list that silently selected all
configured products, scope output without a database target, raw exception
text, success status after incomplete chunks, an implicit shared database
client, process-global table readiness, silent malformed-row omission, binary
float conversion, and fixed two-decimal price storage despite a configured
`0.0001` price increment.

The hardened module remains one path for both explicit standalone use and the
reset caller. It plans only completed UTC minute buckets in non-overlapping
half-open chunks of at most 300 candles, requires one or more explicit product
arguments when `--products` is present, normalizes duplicate products, rejects
non-finite/non-positive lookbacks, and fails preflight above a fixed 1,000 REST
request ceiling. The default seven-product, 24-hour reset plan remains 35
sequential authenticated Get Product Candles requests.

Before constructing the authenticated client or opening a database cursor, the
tool writes sanitized scope to stderr: configured database host/port/name/user,
exact products, completed UTC interval, chunk/granularity/request count and
ceiling, optional-table DDL/upsert action, and no exchange mutation. Dry-run
uses that same plan but constructs no Coinbase client and opens no database
cursor.

Each Coinbase list is validated as one atomic batch before persistence:
required mapping fields, integral minute-aligned unique timestamps within the
requested half-open interval, finite positive OHLC, nonnegative volume, and
OHLC ordering. Missing trading minutes and an empty response remain valid.
Validated Coinbase strings become `Decimal` without an intermediate float and
are sorted only for deterministic persistence; response ordering has no
authority.

`MarketCandleStore` is now bound to one explicit `PostgresDB` instance. Its
readiness state and lock are instance-owned, so preparation for one target
cannot suppress DDL for another target or a later recreated table. Preparation
creates `market_candle_1m` with unconstrained PostgreSQL `NUMERIC` fields and
idempotently widens legacy fixed-scale OHLC/volume columns. Widening preserves
stored values but cannot reconstruct precision discarded by an earlier write.
Each validated chunk remains one independent idempotent `ON CONFLICT` upsert
transaction.

Fetch, validation, or write failure is recorded with an allowlisted code and
exception type, never raw exception or response text; later independent chunks
continue. Standalone incomplete work returns nonzero. After successful
required-schema recreation, the destructive reset invokes the same default
entrypoint with an explicit empty argument list, reports its status, and
deliberately does not convert optional-history failure into reset failure. A
defensive ordinary-exception boundary preserves that rule while allowing an
operator `KeyboardInterrupt` to propagate.

The manifest keeps authenticated REST-read plus PostgreSQL DDL/write
capabilities and its sole supported reset caller. The record moves to enforced
scope disclosure and empty observable debt. At the Stage 3E closeout, the
manifest-wide static contract remained conservatively `not_enforced` pending
the separately reviewed Stage 3F final contract.

The separately reviewed `market_tick` fixed-scale precision fault is now
implemented and validated under `PUBLIC_MARKET_DATA_COMPONENT.md`. It did not
change toolbox behavior or expand Stage 3E.

## Stage 3E Blast Radius

- Runtime and supported entrypoints: no trading-runtime caller or behavior
  changes. Standalone module and direct reset invocation remain the only paths.
- Identifiers: no order identifier is read or written; product IDs are exact
  configured or explicit endpoint/storage targets.
- Concurrency and locks: process-global candle readiness is removed; the one
  database-bound store owns its short readiness lock. The tool remains
  sequential.
- Transactions and existing data: storage preparation is one DDL transaction;
  each validated chunk is one independent upsert transaction. Legacy candle
  columns widen only when the tool is actually run; previously rounded values
  remain rounded outside the refreshed window.
- Failure, retry, recovery, and reset: there is no retry. Independent failures
  continue and produce truthful incomplete status. Reset reports and ignores
  optional-history status only after required-schema recreation succeeds.
- UI, API, protocol, deployment, and bootstrap: unchanged. Candle backfill is
  not a deployment or bootstrap prerequisite and the table has no runtime
  reader.
- Tests: injected fake settings, REST clients, stores, databases, and reset
  entrypoints cover dry-run isolation, request planning, exact decimals,
  malformed batches, failure continuation/sanitization, target-bound DDL,
  truthful exit status, and reset containment.
- External state: implementation and validation do not execute the backfill,
  contact Coinbase, open a live database, deploy, reset, or push Git history.

## Stage 3E Acceptance Criteria

1. Imports are inert; no module-scope configuration/client/database
   construction or `sys.path` mutation remains.
2. Product/window/request inputs are deterministic and bounded before resource
   construction; the default behavior remains 24 completed UTC hours for all
   configured products.
3. Sanitized exact scope precedes client construction and database connection;
   dry-run performs neither external action.
4. Only the public authenticated REST adapter is used. Returned candle batches
   are fully validated before any row from the batch is written.
5. One explicit database-bound store owns DDL and exact-decimal upserts; no
   implicit `database.order.DB_CLIENT` or cross-target readiness flag remains.
6. Incomplete standalone work returns nonzero with sanitized structured
   findings, while reset schema success remains success and operator interrupt
   remains interruptible.
7. The exact four-tool manifest validates with the candle record declaring
   enforced disclosure, its existing three capabilities, empty debt, matching
   digest, sole reset caller, and no execution authority.
8. Fake-only regression coverage, complete local non-external suite,
   changed-Python compilation, diff check, and repository-graph build/check
   pass without executing an operator tool or external command.
9. The task is committed once with `Harden reset-owned candle backfill` and is
   not pushed.

## Stage 3F: Approved Final Capability Contract

The four retained tools already had matching reviewed source digests, empty
observable debt, no execution authority, and implementation-specific coverage
for sanitized disclosure before their first database or Coinbase side effect.
The remaining risk was the transitional version-1 schema itself: it still
described every tool as a candidate, allowed per-tool `not_enforced`
disclosure, retained two obsolete debt categories, and declared the aggregate
contract `not_enforced`. A future manifest could therefore validate while
regressing the final safety state.

Stage 3F replaces that permissive vocabulary with a version-2 final contract.
Every record is `reviewed_retained`; aggregate and per-tool
`pre_side_effect_scope_disclosure` are both required to be `enforced`; the
only runtime enforcement claimed is that disclosure boundary; and
`observable_debt` is structurally fixed to an empty array. Execution authority
remains `not_granted`. The static-governance limitations remain explicit:
the manifest does not isolate credentials, resolve dynamic dispatch or
reflection, verify a runtime target, or prove transitive side effects.

No retained tool source changes. The lifecycle audit already flushes its
sanitized database and identifier scope before opening a cursor. Both fee
diagnostics emit exact product/order scope before authenticated-client
construction. Candle backfill emits its database, product, window, request,
and action scope before client construction, optional-table preparation,
Coinbase reads, or PostgreSQL writes; Stage 3F adds one explicit ordering
regression across those operations. Constructors used only to materialize a
target description remain inert and are not external side effects.

## Stage 3F Blast Radius

- Runtime and supported entrypoints: no production code, import, caller, or
  behavior change. The four retained tool sources remain byte-for-byte
  unchanged.
- Identifiers: no identifier behavior changes. The lifecycle audit continues
  to use `client_order_id` internally and canonical REST-submission evidence
  for exchange-ID resolution; the fee audit still sends only `order_id` to
  Coinbase.
- Concurrency and locks: no lock or thread changes. The lifecycle audit keeps
  the existing serialized read-only cursor boundary and candle storage keeps
  its instance-owned readiness lock.
- Transactions and existing data: no connection, query, DDL, write,
  migration, repair, or data compatibility change; no tool is run.
- Failure, retry, recovery, and reconciliation: unchanged. The schema prevents
  a future manifest from silently accepting disclosure or observable-debt
  regression.
- UI, API, CLI, protocol, deployment, bootstrap, reset, and runtime process:
  unchanged. The reset remains the sole supported candle-backfill caller and
  no restart is required for governance-only files.
- Tests: freeze schema version 2, the final review/disclosure states, empty
  debt, retained static-analysis limitations, and candle pre-side-effect
  ordering without external I/O.
- Documentation and graph: reconcile the toolbox, design-spec index, living
  module/testing references, workflow state, test index, and generated graph.
- External state: no operator tool, Coinbase request, database command,
  deployment, reset, runtime restart, Git push, or `products.json` change.

## Stage 3F Acceptance Criteria

1. Draft 2020-12 validation accepts one exact schema-version-2 manifest and no
   version-1 candidate, `not_enforced`, or nonempty-debt state.
2. All four records are reviewed-retained, grant no execution authority,
   require pre-side-effect scope disclosure, retain exact capabilities and
   callers, and carry empty observable debt.
3. All four source digests and main guards still match, and no retained tool
   source changes.
4. Fake/in-memory coverage proves disclosure precedes the lifecycle-audit
   database cursor, both fee-client constructions, and every candle external
   read/write boundary.
5. The complete local non-external suite, changed-Python compilation, diff
   check, clean release validation, and repository-graph build/check pass
   without executing a tool or external command.
6. The source change is committed once with `Finalize operator toolbox safety
   contract`, followed only by required graph-evidence maintenance, and is not
   pushed.

## Separately Gated Later Work Status

- The negative maker-rate/rebate review was completed under separate operator
  approval on 2026-12-02. Production now accepts finite signed maker telemetry
  but floors prospective profitability at zero; only exact signed REST
  commission is valued as a realized rebate.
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

## Stage 3A Implementation Evidence

- The Draft 2020-12 schema validates the exact ten-entry capability/debt
  manifest; each entry's full-source digest and main guard match the checkout.
- Six additional source-only regressions freeze the reviewed inventory,
  capabilities, debt, sole database writer/reset caller, mutation signatures,
  and direct credential-output sentinel.
- The complete local non-external suite passes with 1,969 tests, 17 skipped,
  and 11 external tests deselected.
- `git diff --check` passes. Repository-graph build/check reports 381 files,
  8,863 symbols, 1,600 indexed tests, and 207 semantic records with no parse
  findings, fatal errors, or mismatches.
- No retained tool, database command, exchange command, deployment, reset, or
  Git push was executed.

## Stage 3B Implementation Evidence

- The exact nine approved paths are absent and frozen separately from the
  Stage 1 and Stage 2 retirement sets.
- The schema validates the exact seven-entry manifest; vocabulary exclusive to
  the retired tools is absent, and remaining source digests and main guards
  match.
- The complete local non-external suite passes with 1,955 tests, 17 skipped,
  and 11 external tests deselected.
- `git diff --check` passes. Repository-graph build/check reports 372 files,
  8,592 symbols, 1,586 indexed tests, and 207 semantic records with no parse
  findings, fatal errors, or mismatches.
- Current span UI, version-1 import compatibility, version-2 export/import,
  cross-venue libraries, candle backfill, runtime source, database state, and
  exchange state remain unchanged. No tool or external command was run.

## Stage 3C Implementation Evidence

- The exact four superseded PostgreSQL probes are absent and frozen separately
  from the Stage 1, Stage 2, and Stage 3B retirement sets.
- The schema validates the exact four-entry manifest. The replacement audit's
  full-source digest, main guard, read-only PostgreSQL capability, enforced
  scope disclosure, and empty observable-debt set match the checkout.
- Twelve fake-cursor unit tests cover identifier parsing, canonical exchange
  mapping, fail-closed ambiguity and missing evidence, one-hop flat lineage,
  nested-row findings, first-statement transaction mode, evidence labels,
  optional market context, pre-connection disclosure, allowlisted queries, and
  exact decimal serialization without opening a database.
- The complete local non-external suite passes with 1,969 tests, 17 skipped,
  and 11 external tests deselected. Changed-Python compilation and
  `git diff --check` pass.
- Repository-graph build/check reports 370 files, 8,642 symbols, 1,600 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- Runtime, schema, data, UI, protocol, deployment, reset, retained fee/candle
  tools, database state, and exchange state remain unchanged. No operator tool,
  live database command, exchange command, deployment, reset, or Git push was
  executed.

## Stage 3D Implementation Evidence

- The exact four-entry manifest validates. Both fee records have matching
  full-source digests, main guards, enforced scope disclosure, authenticated
  REST-read capability only, empty debt, no supported caller, and no execution
  authority; vocabulary exclusive to their removed debt is absent.
- Twelve fake-client unit cases cover exact filtered schedule requests,
  disclosure before client construction, fallback rejection, allowlisted
  account output, two-page fill traversal, numeric Decimal equality, missing
  and repeated cursors, conflicting duplicates, changing order evidence,
  client-ID assertion-only behavior, negative observed commission, and
  sanitized unexpected failures without contacting Coinbase.
- The complete local non-external suite passes with 1,982 tests, 17 skipped,
  and 11 external tests deselected. Changed-Python compilation and
  `git diff --check` pass.
- Repository-graph build/check reports 371 files, 8,717 symbols, 1,611 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- Production REST/FeeManager behavior, runtime, schema, data, UI, protocol,
  deployment, bootstrap, reset, candle backfill, database state, and exchange
  state remain unchanged. No operator tool, live database command, Coinbase
  request, deployment, reset, or Git push was executed.

## Stage 3E Implementation Evidence

- The exact four-entry manifest validates. The candle record has a matching
  full-source digest, sole reset caller, enforced scope disclosure, its three
  reviewed capabilities, empty observable debt, and no execution authority.
- Twenty-seven fake/in-memory cases cover inert dry run, completed-minute and
  ceiling-bounded planning, exact products and target disclosure, batch
  rejection, exact decimals, independent failure continuation, target-local
  DDL, truthful status, reset containment, and interrupt propagation. Static
  governance separately freezes the reviewed capability contract.
- The complete local non-external suite passes with 2,010 tests, 17 skipped,
  and 11 external tests deselected. Changed-Python compilation and
  `git diff --check` pass.
- Repository-graph build/check reports 372 files, 8,791 symbols, 1,630 indexed
  tests, and 207 semantic records with no parse findings, fatal errors, or
  mismatches.
- Runtime, required schema, UI, API, protocol, deployment, and bootstrap remain
  unchanged. No operator tool, live database command, Coinbase request,
  deployment, reset, or Git push was executed.

## Stage 3F Implementation Evidence

- Draft 2020-12 validation accepts the exact schema-version-2 four-tool
  manifest. Every record is `reviewed_retained`, requires enforced
  pre-side-effect scope disclosure, grants no execution authority, retains its
  reviewed capabilities and callers, and has structurally empty observable
  debt. Version-1 candidate, `not_enforced`, and nonempty-debt vocabulary is
  absent from the final schema.
- All four retained source digests and main guards match the checkout, and no
  retained tool source changed. Fake/in-memory regression freezes the final
  contract and proves candle disclosure precedes client construction, storage
  preparation, Coinbase reads, and PostgreSQL writes.
- The complete local non-external suite passes with 2,186 tests and 11 external
  tests deselected. Changed-Python compilation, `git diff --check`, clean
  release validation, and repository-graph build/check pass.
- Runtime, schema, data, UI, API, CLI, protocol, deployment, bootstrap, reset,
  and supported callers remain unchanged. No operator tool, live database
  command, Coinbase request, deployment, reset, runtime restart, Git push, or
  `products.json` change was performed.
