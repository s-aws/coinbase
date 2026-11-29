# Coinbase WebSocket Integration Reference

Reconciled with local code on 2026-11-29. This documents the project's wrapper,
public-component, and private-engine contracts, not a complete current Coinbase
SDK/API specification. Stored payload examples live in `websocket_reference/`.

## Transport ownership

`configuration.py::Subscription` declares public ticker/heartbeat channels and
private user/futures-balance/heartbeat channels. `PublicMarketDataComponent`
runs configured redundant SDK `WSClient` public connections; `OrderEngine`
runs exactly one authenticated `WSUserClient` private connection. Role-specific
lists explicitly drive their respective subscriptions and queues.

`external/coinbase_websocket.py::CoinbaseWebSocketClient` wraps either SDK role:

- `connect`, `disconnect`, `is_connected`
- `subscribe(products, channels, on_message=None, on_error=None)`
- `unsubscribe(products=None, channels=None)`
- `on_message`, `on_error`, `on_open`, `on_close`
- `sleep_with_exception_check`, `get_sdk_client`

The selected SDK client role owns authentication/channel validity. The wrapper
subscribes separately to each channel. Its unsubscribe helper currently forwards
only the first supplied channel; no arguments closes the client. Do not infer
multi-channel unsubscribe support from the plural argument name.

Both owners receive
`external.websocket_connection.run_websocket_connection`, which performs only
the common create/connect/subscribe/poll/disconnect sequence. Public SDK retry
remains factory-owned; private generation, reconnect, and backoff remain
engine-owned.

## Public ingress

`PublicMarketDataComponent.on_message` correlates redundant public events
before attaching local receipt time. The normalized identity hashes channel
plus event payload, excluding connection-local envelope timestamp and sequence.
The first `(replica_id, generation)` source wins one non-refreshing 250 ms
cohort; another source's matching copy is suppressed, while a same-source
repeat opens a new admitted occurrence. Its bounded ticker queue serializes
producer recovery, retains the newest envelope, and carries exact per-product
loss counts. Its worker publishes continuity resets before the retained ticker
reaches the stealth decision scheduler. Coinbase's envelope timestamp and local
ingress monotonic time retain their separate meanings.

Correlation state is process-local, lock-protected, and capped at 10,000
cohorts. Claim-time expiry replaces the former minute-scale bucket-rotation
thread. Missing source identity, invalid timing, serialization failure, or
capacity pressure fails open: uncertain evidence is admitted and reflected in
detached health counters. Coinbase supplies no cross-connection ticker event
ID, so this is a bounded duplicate-reduction heuristic rather than an
exactly-once guarantee.

Every public worker has one stable replica ID. Each SDK `on_open`, including an
SDK-owned retry open, advances that replica's local observation generation and
resets its sequence and heartbeat baselines. The component passively observes
the decoded top-level envelope before channel filtering, payload deduplication,
or queue admission. `PublicFeedHealthTracker` retains fixed-size per-replica
message/channel counts, counter anomalies, and monotonic heartbeat age; invalid
JSON is recorded as an invalid envelope. Unknown channels do not expand state.

These observations are diagnostic only. Coinbase's published WebSocket
material is inconsistent about `sequence_num` scope, and one replica's gap does
not prove aggregate loss across the redundant feed. Sequence or heartbeat gaps,
duplicates, regressions, stale heartbeats, and tracker failures do not reject
ticker events, request reconnect, publish continuity resets, change readiness,
or mutate strategy state. Short-window correlation is admission-local and does
not give those observations authority. An aggregate blind-interval policy
remains separately gated.

## Private ingress

`OrderEngine.on_user_message` retains the complete envelope with connection
generation and one connection-global sequence number. User, futures-balance,
and private-heartbeat envelopes traverse one ordered reducer queue. The private
path does not use public payload-hash deduplication.

Bootstrap phases are AWAITING_SNAPSHOT, BOOTSTRAPPING, LIVE, and DESYNCHRONIZED.
Initial order pages accumulate in batches of 50 until a shorter page completes
the snapshot; bootstrap drift comparison/hydration does not invoke DB, fill,
or follow-up side effects. Known payload malformation, sequence discontinuity,
overflow, conflicting duplicate, or ten-second snapshot timeout fails closed
and requests reconnect. Old-generation work cannot revive the new generation.

Later canonical order rows are atomically admitted per envelope into a bounded
FIFO keyed by internal `client_order_id`. Each COID's complete lifecycle runs in
order, while unrelated IDs may proceed concurrently. `snapshot`, `update`, and
`patch` are wire kinds, separate from row status. EXPIRED is terminal cleanup
without FILLED/CANCELLED replacement semantics. Position errors are isolated
from order processing in mixed messages.

Exact rearm/withdrawal recovery uses the engine's canonical terminal-order path;
absence from an open-order snapshot alone is not cancellation evidence.

## Validation references

`tests/regression/test_user_channel_patch_dispatch.py` verifies the private
contract, `test_public_market_data_component.py` verifies public lifecycle
ownership and passive generation/admission behavior,
`tests/unit/test_public_feed_health.py` verifies bounded replica observations,
`test_redundant_public_ticker_fanout.py` verifies public fan-out,
`tests/unit/test_public_event_correlator.py` verifies bounded occurrence
matching and fail-open behavior,
and the compatibility-named
`tests/unit/test_order_engine_ticker_ingress.py` checks component queue
continuity.
Run the complete local gate in `genai_data/TESTING_STRATEGY.md`. Static samples
and local mocks do not establish current live Coinbase behavior; external
network execution is governed by `docs/EXTERNAL_TESTING_RUNBOOK.md`.
