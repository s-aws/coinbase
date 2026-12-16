# Debugging Strategy

Reconciled with the `prod` checkout on 2026-11-28. Current source and tests
remain the evidence for runtime behavior.

This is the practical debugging workflow for the current engine.

## Core Principles

1. Reproduce first, then patch.
2. Confirm the canonical path before editing (avoid parallel fixes).
3. Preserve ID discipline (`client_order_id` internal, `order_id` exchange).
4. Treat concurrency bugs as lock/ordering bugs until proven otherwise.
5. Validate with the complete local non-external suite before considering the
   fix complete. Run a focused test selection only when the user explicitly
   requests it.

## Recommended Workflow

### Step 1: Classify the incident

Common buckets:
- Parent/child linkage, terminal-decision replay, or cancellation-budget drift
- Stealth reveal/reprice/move anomalies
- Dashboard request/response mismatch
- Fill reconciliation mismatch
- DB transaction/locking errors
- Runtime lifecycle gate behavior (pause/drain/stop)

### Step 2: Identify the canonical source of truth

- Parent/child + statuses: `order_parent` and in-memory orderbook maps
- Stealth state: `stealth_orders` + lifecycle/reveal history tables
- Exact fill truth: validated REST historical fills committed in `fill_ledger`.
  WebSocket evidence is retained separately in `order_observation_audit` and
  provisional high-watermarks in `order_execution_state`.
- Ownership evidence: `order_event_stream` submission rows
- Terminal follow-up outcome: `terminal_follow_up_decisions`, joined by source
  placement `client_order_id` and `FollowUpKind`
- Runtime state: `RuntimeController`

Do not patch using duplicated side channels.

### Step 3: Gather evidence with minimal blast radius

Use read-only probes first.

Suggested commands/scripts:
- focused SQL queries via `database/database.py`
- `genai_tools/debug_<topic>.py` scripts for controlled inspection
- dashboard request contracts from `genai_data/API_REFERENCE.md`;
  `websocket_reference/` contains Coinbase transport samples
- targeted log context from engine payload builders

### Step 4: Verify lock and ordering assumptions

Check:
- which lock guards each mutable structure
- whether hook dispatch is inside or outside lock scope
- whether per-COID serialization is required for the path
- whether disposable claim-ledger state (`processing`/`done`) can block a retry
  after durable lookup or hydration failure

Concurrency regressions often come from valid local code that violates global lock order.

### Step 5: Patch only the canonical path

Examples:
- Terminal follow-up replay issue: preserve the engine/manager/persistence path;
  do not add an economic-value lookup or UI-side duplicate filter.
- Stealth move/reprice race: patch mutation claim/release flow in `StealthOrderManager`.
- Exact-execution gap: patch the single observation/REST reconciliation path,
  not an ad hoc ledger insert or WebSocket fill decomposition.

### Step 6: Add or update regression coverage

Target the exact failure mode with simple coverage.
Prefer extending existing tests in:
- `tests/regression/`
- `tests/integration/`

### Step 7: Run required validation

Run the complete local non-external suite. It includes the mandatory regression
gate. Do not narrow the selection unless the user explicitly requests focused
validation:

```bash
./scripts/run_tests.sh
```

## High-Value Debug Anchors

- `core/order_engine.py`
  - `process_user_order`
  - `_ensure_order_parent_row_exists`
  - follow-up creation/claim paths
  - provisional observation merge and authoritative execution callbacks

- `business/execution_reconciliation.py`
  - complete-pass paging and validation
  - stable-pass convergence, retry, quarantine, and post-commit delivery

- `core/stealth_order_manager.py`
  - `build_reveal_execution_plan`
  - `reveal_order_slice`
  - `process_anchor_repricing_for_product`
  - `rehide_revealed_order`, `cancel_stealth_order`
  - `consume_anchor_rearm_cancellation`, `is_operator_cancel_requested`
  - `build_stealth_move_plan` / `execute_stealth_move`

- `core/startup_reconciler.py`
  - injected local-status evidence validation and drift classification
  - unavailable-evidence handling; repair remains in exact execution

- `database/order.py`
  - schema and canonical writes

- `dashboard_server.py`
  - message handlers and response payloads

## Common Failure Patterns and Fast Checks

### Symptom: duplicate follow-up children
Check:
- whether one row exists for the exact `(source_client_order_id,
  follow_up_kind)` in `terminal_follow_up_decisions`
- whether its `follow_up_client_order_id` identifies the observed durable child
- source/root/execution-owner identity and exchange-ID corroboration conflicts
- whether child, flat `order_parent` linkage, cancellation count, and decision
  committed or rolled back together
- why a process-local claim completed before durable hydration or remained
  retained after a publishable decision; the claim ledger alone is never
  restart evidence

### Symptom: stealth root appears as external parent
Check:
- pre-registration callback from stealth manager/bridge to order engine
- root linkage resolution (`resolve_stealth_chain_root`)

### Symptom: exact execution remains in retry or quarantine
Check:
- immutable accepted identity and the exchange `order_id` mapping
- Get Order before/after signatures and complete List Fills pagination
- fill count, exact size, VWAP, commission, hold, and intended-size checks
- duplicate `exchange_entry_id` rows with changed immutable evidence
- `order_execution_state.last_error`, `quarantine_reason`, stable-pass count,
  next attempt, and effect status
- the runtime `execution_reconciliation` projection for the exact internal
  `client_order_id`, review eligibility, and blocker; a durable blocker is not
  a private-WebSocket reconnect problem

For the supported internally owned price-edit case, keep the runtime paused and
use the console's Execution quarantines review. Verify that the review shows
unchanged size/product/side/identities, a changed accepted limit price, accepted
edit timestamp, complete fill count/size, `FILLED`, and settled. Confirmation
is safe only when the second fetch produces the same `review_digest`. If review
reports a blocker or digest drift, do not alter SQL or force-unquarantine the
row; inspect the named local or Coinbase evidence instead. Successful
confirmation remains pending until the exact reconciler reaches
`CONVERGED`/`APPLIED`; Resume stays blocked before then.

### Symptom: pause/drain still admits new work
Check:
- request message is in originating-msg gate set
- `check_admission` is called before work begins
- category used in inflight tracking

## Using `genai_tools/` Safely

- Place temporary scripts under `genai_tools/`.
- Keep scripts focused and disposable.
- Never promote temporary scripts directly into production modules.
- Document findings in commit notes or updated docs.
- Do not restore a Stage 1, Stage 2, Stage 3B, or Stage 3C retired path from Git history
  to bypass current Execution Core, persistence, identifier, lock,
  test-isolation, target-disclosure, or typed-CLI boundaries. Reintroducing an
  operator capability requires a new focused review and approval.
- The staged inventory and exact retired-surface contract are recorded in
  `design_specs/OPERATOR_TOOLBOX_SAFETY.md`; the four remaining Python tools are
  reviewed-retained but are not implicitly approved to run. The consolidated
  lifecycle audit and both fee diagnostics are hardened for explicit-target,
  scope-disclosed, allowlisted read-only inspection. The current-schedule fee
  tool and historical-order fee tool answer different questions and must not be
  merged into a generic account dump. The candle tool is the sole declared
  database writer and remains callable only by the destructive reset workflow;
  all four records carry structurally empty observable debt.
- Before changing a retained tool, review and intentionally update its exact
  entry in `genai_tools/tool_capabilities.json`. The source digest forces that
  review, while its capability declarations remain static governance rather
  than runtime authorization or sandboxing.

## What Not To Do

- Do not fix symptoms in multiple modules for the same behavior.
- Do not bypass existing lock/claim mechanisms "just for this path".
- Do not replace enum usage with free-form strings.
- Do not change ID semantics to make one test pass.

---

Last reconciled with checkout: 2026-11-30
