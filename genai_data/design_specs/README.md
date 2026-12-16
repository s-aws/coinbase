# Design Specs

## Purpose

Design specs preserve the reviewed rationale, intended contracts, blast radius,
and acceptance criteria for substantial cross-cutting changes. They are tracked
with the code so a normal Git review or revert includes both the implementation
and the design it is meant to satisfy.

They are not transcripts, implementation evidence, project-status logs, or a
second copy of the living architecture documentation.

## Authority

Current code, schema, configuration, and tests remain the evidence for current
behavior. A design spec has authority only within its declared status:

- `DRAFT`: proposal under discussion. It authorizes no implementation.
- `ACCEPTED`: operator-approved intent, scope, constraints, and acceptance
  criteria. It is not proof that any behavior exists.
- `IMPLEMENTING`: accepted design with an explicitly active implementation
  objective in `genai_data/agent_state.md`.
- `IMPLEMENTED`: design reconciled with completed code, tests, living docs, and
  repository-graph evidence. Current behavior must still be verified from those
  implementation artifacts.

The existence of a spec never activates work by itself. `agent_state.md` must
name the active objective, and any per-stage approval required by the spec still
applies. `genai_data/AGENT_CHANGE_WORKFLOW.md` governs investigation, planning,
approval boundaries, implementation, validation, and closeout for every spec
stage.

## Current Spec Index

| Spec | Status | Scope | Read when |
|---|---|---|---|
| [Execution Core](EXECUTION_CORE.md) | `IMPLEMENTED` | Checklist items 5 and 7 complete; transport-neutral commands, owner-backed reads, and instance-owned operator transport | Reviewing commands, queries, execution ownership, exact fill authority, dependency inversion, or future dashboard/CLI command paths |
| [Reconciliation Boundary](RECONCILIATION_BOUNDARY.md) | `IMPLEMENTED` | Checklist item 8 complete: injected open-order status reader and retired obsolete historical-audit surfaces | Reviewing startup/periodic drift reads, exact repair routing, or historical audit boundaries |
| [Operator Toolbox Safety](OPERATOR_TOOLBOX_SAFETY.md) | `IMPLEMENTED` | Stages 1 through 3F complete; the final version-2 contract requires reviewed retention, empty observable debt, no execution authority, and pre-side-effect scope disclosure | Reviewing tracked `genai_tools` retention, capability safety, or future operator-command promotion |
| [Terminal Follow-Up Origination](TERMINAL_FOLLOW_UP_ORIGINATION.md) | `IMPLEMENTED` | Restart-idempotent terminal decisions plus atomic managed-child, flat-lineage, and cancellation-budget commit | Reviewing filled/cancelled follow-up identity, replay, cap concurrency, or recovery |
| [Reviewed Execution-Quarantine Recovery](EXECUTION_QUARANTINE_RECOVERY.md) | `IMPLEMENTED` | PAUSED-only digest review and exact local transition for a fully filled internal price-only Coinbase edit | Reviewing execution quarantine, externally edited internal orders, exact fill recovery, Resume blocking, or operator reconciliation evidence |
| [Operator Console](OPERATOR_CONSOLE.md) | `IMPLEMENTED` | Stages 1 through 6B complete: the typed same-origin console is the sole supported browser operator client; standalone HTML prototypes are retired | Reviewing operator UI, protocol, frontend tooling, static delivery, or deployment prerequisites |
| [Operator Protocol](OPERATOR_PROTOCOL.md) | `IMPLEMENTED` | Stage 1 framing, Stage 2A bidirectional contracts, and Stage 7.2 clean typed-command surface | Reviewing operator wire framing, method dispatch, identifiers, errors, results, notifications, or backup versions |
| [Public Market-Data Component](PUBLIC_MARKET_DATA_COMPONENT.md) | `IMPLEMENTED` | Checklist item 6 and all approved amendments complete, including crossed-quote admission | Reviewing public feed ownership, symbol routing, subscriptions, replica health/continuity, structural, numeric, or quote-coherence admission, telemetry identity, metrics hydration, ticker persistence, precision, or continuity boundaries |
| [Durable Stealth Lifecycle Delivery](DURABLE_STEALTH_LIFECYCLE.md) | `IMPLEMENTED` | Checklist item 9; placement recovery, atomic lifecycle delivery, and cleanup-safe audit retention complete; Stage 9.4 retains one process | Reviewing stealth placement admission/recovery, lifecycle transition durability, outbox ordering, audit retention, or future process boundaries |
| [Process-Boundary Reassessment](PROCESS_BOUNDARY_REASSESSMENT.md) | `IMPLEMENTED` | Checklist item 9, Stage 9.4; retain one modular-monolith process and define future extraction prerequisites | Reviewing deployment-unit extraction, service boundaries, worker supervision, cross-process replay, or scaling triggers |
| [Post-Modularization Performance Baseline and Optimization](PERFORMANCE_BASELINE_AND_OPTIMIZATION.md) | `IMPLEMENTED` | Stage 10 is complete through the deploy-only reference-host regression gate and architecture reassessment; one modular-monolith process is retained | Reviewing performance instrumentation, benchmarks, latency, throughput, contention, resource budgets, SLOs, or post-modularization optimization |
| [WebSocket Resilience](WEBSOCKET_RESILIENCE.md) | `IMPLEMENTED` | Self-healing public replicas, aggregate-blindness strategy gating, private-feed reconciliation barrier, typed admission interlock, and independent console feed health | Reviewing WebSocket failure/recovery, feed-owned admission, public continuity, private bootstrap/reconciliation, or operator feed-health visibility |

Read only the task-relevant spec. Do not bulk-load this directory.

## Lifecycle

1. Review current code, tests, documentation, and graph evidence before writing
   a spec.
2. Record unresolved choices explicitly and keep the status `DRAFT`.
3. Change to `ACCEPTED` only after explicit operator approval of the material
   decisions and staged plan.
4. Change to `IMPLEMENTING` only when `agent_state.md` names that implementation
   as active. An accepted multi-stage spec may still require separate approval
   before each stage.
5. Update the spec in the same change set when implementation evidence changes
   its contract, blast radius, or acceptance criteria. Never silently rewrite an
   accepted decision.
6. Change to `IMPLEMENTED` only after code, required tests, living docs, and the
   repository graph are reconciled and validated.
7. Remove rejected or superseded specs from the active tree after recording the
   replacement where applicable. Git history is the durable archive.

Approval of investigation, findings, or a design status is not implementation
approval unless the immediately proposed stage and implementation boundary were
explicitly approved under the reviewed change workflow.

## Content Rules

- Describe decisions and externally meaningful contracts, not line-by-line code.
- Link to source, tests, living docs, boundary declarations, and graph tasks
  instead of copying inventories that already have one authoritative owner.
- State ownership, identifier, concurrency, transaction, failure, and recovery
  semantics explicitly when they are relevant.
- Separate scope from non-goals and distinguish current evidence from proposed
  behavior.
- Use `client_order_id` for internal order identity and enums from
  `core/enums.py` in every proposed runtime contract.
- Keep progress and immediate next actions in `agent_state.md`, not in the spec.

Start new specs from [TEMPLATE.md](TEMPLATE.md).
