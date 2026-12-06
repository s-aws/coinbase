# Order Movement and Rearm

Reconciled on 2026-11-28. The checkout has three distinct existing behaviors;
none permits reparenting a child beneath another child.

## Cancelled parent move

`business/move_manager.py::MoveManager` owns `can_move_order`, `move_order`,
`pre_mark_for_move`, `execute_pending_move_for_order`, and `get_move_history`.
It consumes the required `CancelledOrderMovePersistence` protocol and contains
no database import. `DatabaseOrderPersistenceAdapter` delegates that capability
to the canonical `database.order` helpers with an explicit database client.
A moved cancelled parent creates a new root with its own UUID client ID and an
`order_moves` audit relationship. The original row remains for audit; existing
children are not automatically moved or reparented.

`order_parent.status` describes the exact execution row, not the aggregate
state of the flat strategy chain. A root may remain `FILLED` while later child
execution units are open or terminal. Every fill-originated follow-up remains
linked directly to that same root, so the root aggregates lineage and strategy
authority rather than the statuses of those execution units. Accordingly,
`can_move_order` is only a structural/idempotency preflight: it checks that the
supplied move target exists and has no completed move. It does not infer
cancellation eligibility from the root row's status. The current automatic
workflow establishes its trigger in
`OrderEngine` and permits only cancellation of the root itself to consume the
root's pending move. Any future child-triggered move needs an explicit source
execution-unit ID, durable trigger audit, and defined sibling semantics. That
sibling question is not span-specific: replacements and other future
execution-allocation policies can also leave multiple children under one root.

Premarking records a pending move (`move_on_cancel=true`) before cancellation.
Sequential premarking reuses `can_move_order`, so a root with completed move
history cannot acquire a new pending intent through `MoveManager`.
The engine cancellation handler checks that pending move through its injected
persistence capability before normal replacement logic, but only when the
cancelled `client_order_id` is the original root itself; cancellation of a
child or distinct exchange placement cannot consume the root's pending move.
`OrderEngine` uses one private construction path for both manual and
cancel-triggered `MoveManager` use, and `main.py` supplies the same adapter used
by the other execution persistence ports. The
abandoned dashboard CRUD/history commands were removed; `MoveManager` remains
the single lifecycle implementation for existing internal callers and future
reviewed command surfaces. This cancelled-parent mechanism is separate from a
revealed stealth placement move.

Automatic pending completion has one guarded persistence path. A partial unique
index permits one unfinished pending row per original root. Finalization locks
the original `order_parent` row as the cross-path completion mutex, checks for
completed history in the next READ COMMITTED statement, then claims the exact
pending row and inserts its replacement while completing that audit row in one
CTE statement. The enclosing transaction is atomic. A stale, missing, already
completed, or concurrently completed row creates no replacement and is
reported as failure. The committed replacement is added to the in-memory
orderbook but is not placed on Coinbase; normal reviewed lifecycle commands
would be required for any later placement.

Manual `move_order` creates the replacement root and its completed audit row
through one `create_manual_order_move` transaction. The caller must supply a
canonical UUID `manual_move_command_id`; the manager also persists a SHA-256
fingerprint of the normalized immutable request. The transaction locks the
original parent before checking that command and existing completion history.
An exact command retry returns the original `move_id` and replacement
`client_order_id`; reuse with a different root or normalized payload is a
conflict. Different command IDs racing for one root serialize on the parent,
so one creates the replacement and the other observes already-completed
history. A unique partial command-ID index also arbitrates the same command ID
racing across different roots. Either the replacement and completed audit both
commit or neither survives; only then is the root published to the in-memory
orderbook without overwriting already-live cache state.

This command guard does not impose one completed row per original root: the
schema retains one-to-many historical audit rows and existing rows remain valid
with null command fields. Completed history is the logical completion guard,
not a root-level uniqueness constraint. A manual completion can leave older
pending intent as retained audit evidence, but the shared parent-row guard
prevents that pending row from later creating a second replacement.

`get_order_move` is the completed-only point reader: it requires a non-null
replacement ID and deterministically returns the latest linked row. Pending
intent is available only through the dedicated pending reader and remains in
the plural audit history. `has_order_moved` likewise excludes pending-only
intent. A legacy or concurrently produced completed-plus-pending state cannot
create another replacement, but its pending evidence is retained and the
automatic cancellation handler reports failure without falling through to a
normal child.

No UI, API, CLI, JSON-RPC method, security rule, or exchange action is added by
this internal contract. Any future operator method must carry its own
method-specific `manual_move_command_id`; the JSON-RPC request ID remains
correlation-only and must not be reused as durable command identity. A prior
focused repair corrected pending-create exception logging so database failures
retain the original fail-soft `None` result.

## Revealed stealth move

`core/stealth_order_manager.py::StealthOrderManager.build_stealth_move_plan` resolves the configured
logical price, actual submitted price, size, movement context, and placement
identity. `execute_stealth_move` performs the explicit move-revealed action and
writes `stealth_order_moves` evidence. The dashboard exposes
`move_revealed_stealth_order` through the bridge's per-SID mutation ownership.

The logical stealth identity and original flat root linkage remain stable;
replacement placements have their own `client_order_id` and exchange
`order_id`. Move/reprice/Rehide claims prevent conflicting concurrent mutations.
Do not infer final exchange closure from a non-raising REST call or erase live
identifiers to make local status appear consistent.

## Automatic repricing and manual Rehide

Automatic revealed anchor repricing and manual Rehide share
`_request_revealed_rearm`, persisted `anchor_repricing_state_json.pending_rearm`,
and `consume_anchor_rearm_cancellation`. They request cancellation and create
no replacement inline. Only exact zero-fill terminal confirmation returns the
same logical order to HIDDEN; its normal condition policy owns later reveals.
An anchor price that quantizes to the current venue price is a no-op and must
not create cancellation or rearm intent.

Manual Rehide preserves price, conditions, sizing, linkage, and repricing
metrics. It requires one fully accounted zero-fill placement, bridge readiness,
and atomic RUNNING admission. A successful request acknowledges persisted
intent, not a hidden state. Multi-live or partially filled exposure cannot use
this minimal rearm path. Confirmed rearm establishes `reveal_armed_at` and fresh
placement client IDs for later reveals.

Intentional project Cancel supersedes a pending rearm with
`return_to_hidden=false` and a durable `operator_cancel_requested_at` marker.
It stops source triggers/follow-ups immediately while exact withdrawal recovery
continues. External cancellation remains eligible for normal replacements.

## Validation and navigation

See `API_REFERENCE.md` for request/result fields, `DATA_MODELS.md` for pending
intent fields, and `ORDER_ID_HANDLING.md` for client/exchange ID boundaries.
Relevant checked-in tests include `tests/unit/test_order_moves.py`,
`tests/unit/test_cancelled_order_move_persistence.py`,
`tests/regression/test_stealth_move_revealed.py`,
`tests/regression/test_anchor_reprice_phantom_parent.py`, and manual Rehide /
operator-cancel regressions. Run the complete gate in `TESTING_STRATEGY.md`.
