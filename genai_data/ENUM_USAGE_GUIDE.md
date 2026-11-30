# Enum Usage Guide

Reconciled on 2026-11-30 from `core/enums.py`. Import directly from that module;
`core/__init__.py` re-exports only a subset. Use enum members inside domain code
and `.value` for persisted/wire values. UI JSON uses the same wire values.

`OrderStatus` is exchange-placement lifecycle. `WebSocketEventType` is envelope
kind (`snapshot`, `update`, `patch`), and `UserFeedPhase` is connection bootstrap
state. Synthetic legacy `OrderStatus.UPDATE`/`SNAPSHOT` are not canonical live
order statuses. Logical `StealthOrderStatus.CANCELLED` may precede confirmed
withdrawal: preserve tracked exposure and operator-stop intent.

`ProductType` contains SPOT and FUTURE; perpetual/expiring classification is
separate in `ContractExpiryType`. Use the shared `normalize_product_type` helper in `calculation/resolver.py` rather than guessing
expiry month strings.

## Current enum inventory

| Enum | Members and wire values |
| --- | --- |
| `OrderSide` | `BUY=BUY`, `SELL=SELL` |
| `OrderStatus` | `PENDING=PENDING`, `OPEN=OPEN`, `FILLED=FILLED`, `CANCELLED=CANCELLED`, `EXPIRED=EXPIRED`, `FAILED=FAILED`, `QUEUED=QUEUED`, `CANCEL_QUEUED=CANCEL_QUEUED`, `EDIT_QUEUED=EDIT_QUEUED`, `UPDATE=UPDATE`, `SNAPSHOT=SNAPSHOT` |
| `OrderPlacementOutcome` | `ACCEPTED=ACCEPTED`, `REJECTED=REJECTED`, `INDETERMINATE=INDETERMINATE` |
| `StealthOrderStatus` | `HIDDEN=HIDDEN`, `PENDING=PENDING`, `TRIGGERED=TRIGGERED`, `REVEALED=REVEALED`, `ERROR=ERROR`, `EXECUTED=EXECUTED`, `CANCELLED=CANCELLED` |
| `OrderType` | `LIMIT=LIMIT`, `MARKET=MARKET`, `STOP_LIMIT=STOP_LIMIT` |
| `TimeInForce` | `GOOD_UNTIL_CANCELLED=GOOD_UNTIL_CANCELLED`, `IMMEDIATE_OR_CANCEL=IMMEDIATE_OR_CANCEL`, `FILL_OR_KILL=FILL_OR_KILL`, `GOOD_UNTIL_DATE_TIME=GOOD_UNTIL_DATE_TIME`, `GTC=GOOD_UNTIL_CANCELLED`, `IOC=IMMEDIATE_OR_CANCEL`, `FOK=FILL_OR_KILL`, `GTD=GOOD_UNTIL_DATE_TIME` |
| `TriggerStatus` | `UNKNOWN_TRIGGER_STATUS=UNKNOWN_TRIGGER_STATUS`, `INVALID_ORDER_TYPE=INVALID_ORDER_TYPE`, `STOP_PENDING=STOP_PENDING`, `STOP_TRIGGERED=STOP_TRIGGERED` |
| `ProductType` | `SPOT=SPOT`, `FUTURE=FUTURE` |
| `ProductStatus` | `OPEN=OPEN`, `CLOSED=CLOSED`, `POST_ONLY=POST_ONLY`, `LIMIT_ONLY=LIMIT_ONLY` |
| `ContractExpiryType` | `PERPETUAL=PERPETUAL`, `EXPIRING=EXPIRING`, `UNKNOWN_CONTRACT_EXPIRY_TYPE=UNKNOWN_CONTRACT_EXPIRY_TYPE` |
| `ProductVenue` | `CBE=CBE`, `FCM=FCM` |
| `FeeScheduleSource` | `DEFAULT=default`, `COINBASE=coinbase` |
| `LiquidityAssumption` | `MAKER=maker`, `TAKER=taker` |
| `Direction` | `ABOVE=above`, `BELOW=below` |
| `RoundingDirection` | `UP=up`, `DOWN=down`, `NEAREST=nearest` |
| `PriceRoundingPolicy` | `SIDE_CONSERVATIVE=side_conservative`, `NEAREST=nearest`, `UP=up`, `DOWN=down` |
| `FollowUpRevealDirection` | `SAME=same`, `OPPOSITE=opposite` |
| `FollowUpKind` | `FILLED=filled`, `CANCELLED=cancelled` |
| `TerminalFollowUpDecision` | `CHILD_CREATED=child_created`, `POLICY_DISABLED=policy_disabled`, `OPERATOR_STOPPED=operator_stopped`, `EXTERNAL_ORDER=external_order`, `UNPROFITABLE=unprofitable`, `REPLACEMENT_CAP_EXHAUSTED=replacement_cap_exhausted`, `ROOT_MOVED=root_moved` |
| `StealthMutationKind` | `MOVE=move`, `REPRICE=reprice`, `REHIDE=rehide` |
| `StealthMoveReason` | `MANUAL_USER_MOVE=manual_user_move`, `OPERATOR_REPRICE=operator_reprice` |
| `RevealPricingPolicy` | `CONFIGURED_LIMIT=configured_limit`, `TOP_OF_BOOK=top_of_book`, `MIDPOINT=midpoint` |
| `RevealPriceSource` | `CONFIGURED_LIMIT=configured_limit`, `TICKER_BEST_BID=ticker_best_bid`, `TICKER_BEST_ASK=ticker_best_ask`, `TICKER_MIDPOINT=ticker_midpoint`, `UNAVAILABLE=unavailable` |
| `RevealConditionType` | `PRICE_THRESHOLD=price`, `CUMULATIVE_VOLUME=cumulative_volume`, `TIME_DELAY=time_delay`, `SPREAD=spread`, `PRODUCT_RATIO=product_ratio`, `COMPOSITE=composite` |
| `StealthWakePurpose` | `CONDITION_HOLD=condition_hold`, `TIME_DELAY=time_delay`, `ADMISSION_RETRY=admission_retry`, `ANCHOR_REPRICE=anchor_reprice`, `COMPATIBILITY_RECHECK=compatibility_recheck` |
| `MarketEventMode` | `NORMAL=normal`, `STALE_INVALIDATION=stale_invalidation` |
| `MarketContinuityCause` | `AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL=aggregate_public_feed_blind_interval`, `PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE=public_feed_continuity_observer_failure`, `PUBLIC_TICKER_STRUCTURE_INVALID=public_ticker_structure_invalid`, `PUBLIC_TICKER_QUEUE_LOSS=public_ticker_queue_loss`, `STEALTH_MARKET_QUEUE_LOSS=stealth_market_queue_loss` |
| `TickerPublicationDisposition` | `ACCEPTED=accepted`, `STALE_INVALIDATION=stale_invalidation` |
| `PublicTickerStructureFault` | `INVALID_EVENTS_CONTAINER=invalid_events_container`, `INVALID_EVENT=invalid_event`, `INVALID_TICKERS_CONTAINER=invalid_tickers_container`, `INVALID_TICKER_ROW=invalid_ticker_row`, `INVALID_PRODUCT_ID=invalid_product_id`, `UNCONFIGURED_PRODUCT_ID=unconfigured_product_id` |
| `PublicTickerQuoteFault` | `CROSSED_BID_ASK=crossed_bid_ask` |
| `RepricingReferenceSource` | `LAST_TRADE=last_trade`, `MIDPOINT=midpoint`, `TOP_OF_BOOK=top_of_book` |
| `RepricingDistanceType` | `PERCENT=P`, `ABSOLUTE=A` |
| `RepricingUpdateMode` | `ADAPTIVE=adaptive`, `FIXED=fixed` |
| `WebSocketEventType` | `SNAPSHOT=snapshot`, `UPDATE=update`, `PATCH=patch` |
| `UserFeedPhase` | `AWAITING_SNAPSHOT=awaiting_snapshot`, `BOOTSTRAPPING=bootstrapping`, `LIVE=live`, `DESYNCHRONIZED=desynchronized` |
| `PublicFeedReplicaPhase` | `NEVER_OPENED=never_opened`, `OPEN=open`, `CLOSED=closed` |
| `PublicFeedObservationType` | `INVALID_ENVELOPE=public_feed_invalid_envelope`, `GENERATION_MISMATCH=public_feed_generation_mismatch`, `INVALID_SEQUENCE=public_feed_invalid_sequence`, `SEQUENCE_DUPLICATE=public_feed_sequence_duplicate`, `SEQUENCE_GAP=public_feed_sequence_gap`, `SEQUENCE_REGRESSION=public_feed_sequence_regression`, `INVALID_HEARTBEAT_COUNTER=public_feed_invalid_heartbeat_counter`, `HEARTBEAT_DUPLICATE=public_feed_heartbeat_duplicate`, `HEARTBEAT_GAP=public_feed_heartbeat_gap`, `HEARTBEAT_REGRESSION=public_feed_heartbeat_regression` |
| `EventTriggerType` | `STEALTH_CONDITION=stealth_condition`, `FOLLOW_UP=follow_up` |
| `EventSourceChannel` | `PLACEMENT_PRE_HOOK=placement_pre_hook`, `WS_USER=ws_user`, `FILL_HOOK=fill_hook`, `REST_FILL=rest_fill`, `REST_SUBMIT=rest_submit`, `PLACEMENT_POST_HOOK=placement_post_hook`, `STEALTH_LIFECYCLE_HOOK=stealth_lifecycle_hook`, `STEALTH_LIFECYCLE_OUTBOX=stealth_lifecycle_outbox`, `ORDER_ENGINE_OPEN=order_engine_open_handler`, `ORDER_ENGINE_TERMINAL=order_engine_terminal_handler` |
| `EventStreamType` | `STEALTH_CONDITION_MET=stealth_condition_met`, `FILL_RECORDED=fill_recorded`, `ORDER_SUBMITTED=order_submitted`, `STEALTH_REVEALED=stealth_revealed`, `STEALTH_FOLLOW_UP_CREATED=stealth_follow_up_created` |
| `ChannelType` | `TICKER=ticker`, `LEVEL2=level2`, `MARKET_TRADES=market_trades`, `CANDLES=candles`, `HEARTBEATS=heartbeats`, `STATUS=status`, `TICKER_BATCH=ticker_batch`, `USER=user`, `FUTURES_BALANCE_SUMMARY=futures_balance_summary`, `SUBSCRIPTIONS=subscriptions` |
| `RiskManagementType` | `MANAGED_BY_FCM=MANAGED_BY_FCM`, `MANAGED_BY_VENUE=MANAGED_BY_VENUE`, `UNKNOWN_RISK_MANAGEMENT_TYPE=UNKNOWN_RISK_MANAGEMENT_TYPE` |
| `StealthLifecycleEvent` | `CREATED=CREATED`, `CONDITION_WATCHING=CONDITION_WATCHING`, `CONDITION_RESET=CONDITION_RESET`, `CONDITION_MET=CONDITION_MET`, `REVEAL_ATTEMPTED=REVEAL_ATTEMPTED`, `PLACEMENT_BLOCKED=PLACEMENT_BLOCKED`, `REVEAL_FAILED=REVEAL_FAILED`, `REVEAL_SUCCEEDED=REVEAL_SUCCEEDED`, `FILL_RECEIVED=FILL_RECEIVED`, `EXECUTED=EXECUTED`, `CANCELLED=CANCELLED`, `ERROR=ERROR` |
| `StealthLifecycleDeliveryStatus` | `PENDING=PENDING`, `LEASED=LEASED`, `RETRY=RETRY`, `DELIVERED=DELIVERED`, `QUARANTINED=QUARANTINED` |
| `TargetMovementType` | `PERCENTAGE=P`, `ABSOLUTE=A` |
| `EngineState` | `STARTING=STARTING`, `RUNNING=RUNNING`, `PAUSING=PAUSING`, `PAUSED=PAUSED`, `DRAINING=DRAINING`, `STOPPED=STOPPED` |
| `OperatorRpcMethod` | Versioned `v1.session.*`, `v1.runtime.*`, `v1.stealth.*`, and `v1.strategy.*` request methods; see `operator_api/schema.json` for params |
| `OperatorNotificationMethod` | `RUNTIME_PROJECTION=v1.projection.runtime`, `STEALTH_ORDERS_PROJECTION=v1.projection.stealth_orders`, `MARKET_TICKER=v1.market.ticker`, `MARKET_SPREAD_SNAPSHOT=v1.market.spread_snapshot` |
| `OperatorOutcome` | `SUCCEEDED=succeeded`, `ACCEPTED_PENDING=accepted_pending`, `PARTIAL=partial` |
| `OperatorErrorReason` | Stable `error.data.reason` vocabulary for operator RPC failures |
| `OperatorRpcErrorCode` | Standard JSON-RPC codes plus reserved application codes `-32001` through `-32004` |
| `HotpointPlacementPolicy` | `WINDOW_CENTER=WINDOW_CENTER`, `LAST_FILL=LAST_FILL`, `MEAN_OF_FILLS=MEAN_OF_FILLS` |
| `HotpointFillSource` | `OWN_ORDERS=OWN_ORDERS`, `TAPE=TAPE` |

## Example

```python
from core.enums import OrderSide, OrderStatus, TargetMovementType

side = OrderSide.BUY
status = OrderStatus.OPEN
parent_payload = {
    "client_order_id": client_order_id,
    "side": side.value,
    "status": status.value,
    "target_movement_type": TargetMovementType.PERCENTAGE.value,
}
```

Validate incoming strings with the relevant enum at existing boundaries. Do not
add a parallel normalizer or new status without reviewing the persistence,
dashboard, lifecycle, and regression contracts. Internal ownership always uses
`client_order_id`; see `ORDER_ID_HANDLING.md`.
