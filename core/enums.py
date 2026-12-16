"""Enums for trading engine - Order states, product types, conditions, etc.

This module defines all fixed enumeration types used throughout the trading system,
derived from Coinbase API responses and WebSocket messages. Using enums improves:
- Type safety and IDE autocomplete
- Code readability and maintainability
- Consistency across the codebase
"""

from enum import Enum, IntEnum


# ============================================================================
# ORDER ATTRIBUTES
# ============================================================================

class OrderSide(str, Enum):
    """Direction of an order - BUY or SELL."""
    BUY = "BUY"
    SELL = "SELL"


class OrderStatus(str, Enum):
    """Exchange-placement lifecycle status, not logical stealth intent.
    
    From Coinbase API: PENDING/QUEUED, OPEN, FILLED, CANCELLED, EXPIRED,
    FAILED, and queued cancel/edit transitions.

    CANCELLED says a placement ended at the exchange. Rehide/reprice may
    consume it and return the owning stealth order to HIDDEN; it must not
    blindly overwrite that logical state. External cancellations may replace.

    ``UPDATE`` and ``SNAPSHOT`` are legacy synthetic compatibility statuses.
    Current authenticated WebSocket envelope kinds live in
    :class:`WebSocketEventType` and are not order lifecycle status values.
    """
    PENDING = "PENDING"
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    QUEUED = "QUEUED"
    CANCEL_QUEUED = "CANCEL_QUEUED"
    EDIT_QUEUED = "EDIT_QUEUED"
    UPDATE = "UPDATE"
    SNAPSHOT = "SNAPSHOT"


class OrderPlacementOutcome(str, Enum):
    """Truthful classification of an exchange placement attempt.

    This outcome is deliberately separate from :class:`OrderStatus`.  A REST
    response classifies whether Coinbase accepted the submission; websocket
    events and reconciliation establish the later lifecycle status.

    - ACCEPTED: Coinbase explicitly reported success and returned a usable
      exchange order id for the expected client order id.
    - REJECTED: Coinbase explicitly reported ``success=False``.
    - INDETERMINATE: Acceptance cannot be proven (for example a transport
      exception, malformed response, missing exchange id, or mismatched client
      order id).  Callers must not treat this as accepted or automatically
      submit the same intent again.
    """

    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    INDETERMINATE = "INDETERMINATE"


class StealthPlacementAttemptKind(str, Enum):
    """Origin of one durable stealth exchange-placement attempt."""

    REVEAL = "REVEAL"
    POST_ONLY_RETRY = "POST_ONLY_RETRY"
    MOVE = "MOVE"


class StealthPlacementAttemptStatus(str, Enum):
    """Durable state of one stealth placement-attempt journal row."""

    PREPARED = "PREPARED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    INDETERMINATE = "INDETERMINATE"
    ABORTED = "ABORTED"
    QUARANTINED = "QUARANTINED"


class StealthLifecycleDeliveryStatus(str, Enum):
    """Durable delivery state for one immutable lifecycle outbox row."""

    PENDING = "PENDING"
    LEASED = "LEASED"
    RETRY = "RETRY"
    DELIVERED = "DELIVERED"
    QUARANTINED = "QUARANTINED"


class CancelRequestOutcome(str, Enum):
    """Truthful classification of one exchange cancellation response.

    The response describes only whether Coinbase accepted the cancellation
    request. Authenticated order observations and exact reconciliation remain
    authoritative for the eventual terminal lifecycle state.
    """

    REQUESTED = "REQUESTED"
    REJECTED = "REJECTED"
    INDETERMINATE = "INDETERMINATE"


class ExecutionObservationSource(str, Enum):
    """Provenance of a durable exchange-order observation."""

    WS_USER = "WS_USER"
    WS_SNAPSHOT = "WS_SNAPSHOT"
    PLACEMENT_RESPONSE = "PLACEMENT_RESPONSE"
    REST_RECONCILIATION = "REST_RECONCILIATION"


class ExecutionSyncStatus(str, Enum):
    """Durable state of exact REST execution reconciliation."""

    IDLE = "IDLE"
    PENDING = "PENDING"
    VERIFYING = "VERIFYING"
    STABILIZING = "STABILIZING"
    CONVERGED = "CONVERGED"
    RETRY = "RETRY"
    QUARANTINED = "QUARANTINED"


class ExecutionEffectStatus(str, Enum):
    """Delivery state for the strategy effect of a converged terminal order."""

    NONE = "NONE"
    PENDING = "PENDING"
    APPLIED = "APPLIED"
    QUARANTINED = "QUARANTINED"


class ExecutionReconciliationReason(str, Enum):
    """Why an order requires an authoritative REST refresh."""

    CUMULATIVE_ADVANCE = "CUMULATIVE_ADVANCE"
    TERMINAL_OBSERVATION = "TERMINAL_OBSERVATION"
    SNAPSHOT_ADVANCE = "SNAPSHOT_ADVANCE"
    STARTUP_CLOSED = "STARTUP_CLOSED"
    OPEN_STATUS_CONTRADICTION = "OPEN_STATUS_CONTRADICTION"
    PENDING_REARM = "PENDING_REARM"
    PERIODIC_FILL = "PERIODIC_FILL"
    ACCEPTED_PLACEMENT = "ACCEPTED_PLACEMENT"
    VENUE_TERMS_REVISION = "VENUE_TERMS_REVISION"


class ExecutionQuarantineReason(str, Enum):
    """Operator-recoverable exact-execution contradiction classes.

    Most reconciliation quarantine text remains diagnostic and deliberately
    has no automated recovery path.  This enum names only contradictions with
    a reviewed, typed recovery contract.
    """

    INTERNAL_VENUE_TERMS_REVISION = (
        "Coinbase terms changed for an internally owned order"
    )


class VenueRevisionEvidenceSource(str, Enum):
    """Authority that allowed one accepted venue-term revision to advance."""

    EXTERNAL_ORDER = "EXTERNAL_ORDER"
    OPERATOR_REVIEWED_INTERNAL_PRICE_EDIT = (
        "OPERATOR_REVIEWED_INTERNAL_PRICE_EDIT"
    )


class ManualMoveCommitOutcome(str, Enum):
    """Durable persistence outcome for one manual cancelled-parent move."""

    CREATED = "CREATED"
    REPLAYED = "REPLAYED"
    ALREADY_MOVED = "ALREADY_MOVED"
    COMMAND_CONFLICT = "COMMAND_CONFLICT"
    PARENT_NOT_FOUND = "PARENT_NOT_FOUND"


class StealthOrderStatus(str, Enum):
    """Status of a stealth order throughout its internal lifecycle.
    
    Distinct from OrderStatus (which tracks API-visible states like OPEN, FILLED).
    StealthOrderStatus tracks the internal reveal and execution lifecycle of stealth orders.
    
    - HIDDEN: No live placement; eligible to evaluate/reveal (also after rehide)
    - PENDING: Reveal condition partially met, watching for full trigger
    - TRIGGERED: Reveal condition fully met, pending placement on exchange
    - REVEALED: Order partially or fully revealed to exchange
    - ERROR: Exchange placement was rejected or could not be proven accepted;
      terminal until an explicit operator recovery workflow is implemented
    - EXECUTED: Order fully executed
    - CANCELLED: Logical order stopped. An intentional project cancel stops
      triggers/follow-ups immediately, but exchange withdrawal may still be
      pending; tracked placement identity is retained until confirmation.
    """
    HIDDEN = "HIDDEN"
    PENDING = "PENDING"
    TRIGGERED = "TRIGGERED"
    REVEALED = "REVEALED"
    ERROR = "ERROR"
    EXECUTED = "EXECUTED"
    CANCELLED = "CANCELLED"


class OrderType(str, Enum):
    """Type of order - how it executes.
    
    From Coinbase API: LIMIT, MARKET, STOP_LIMIT
    """
    LIMIT = "LIMIT"
    MARKET = "MARKET"
    STOP_LIMIT = "STOP_LIMIT"


class OrderResponseType(str, Enum):
    """Legacy programmatic order-response discriminator."""

    ORDER = "ORDER"


class TimeInForce(str, Enum):
    """How long an order remains valid.
    
    - GTC (GOOD_UNTIL_CANCELLED): Order stays until filled or manually cancelled
    - IOC (IMMEDIATE_OR_CANCEL): Fill immediately; cancel any unfilled remainder
    - FOK (FILL_OR_KILL): Fill entire order immediately or cancel (no partial)
    - GTD (GOOD_UNTIL_DATE_TIME): Order expires at specified end_time
    """
    GOOD_UNTIL_CANCELLED = "GOOD_UNTIL_CANCELLED"
    IMMEDIATE_OR_CANCEL = "IMMEDIATE_OR_CANCEL"
    FILL_OR_KILL = "FILL_OR_KILL"
    GOOD_UNTIL_DATE_TIME = "GOOD_UNTIL_DATE_TIME"

    # Aliases for convenience
    GTC = "GOOD_UNTIL_CANCELLED"
    IOC = "IMMEDIATE_OR_CANCEL"
    FOK = "FILL_OR_KILL"
    GTD = "GOOD_UNTIL_DATE_TIME"


class TriggerStatus(str, Enum):
    """Status of trigger/stop order.
    
    From Coinbase API: UNKNOWN_TRIGGER_STATUS, INVALID_ORDER_TYPE, STOP_PENDING, STOP_TRIGGERED
    """
    UNKNOWN_TRIGGER_STATUS = "UNKNOWN_TRIGGER_STATUS"
    INVALID_ORDER_TYPE = "INVALID_ORDER_TYPE"
    STOP_PENDING = "STOP_PENDING"
    STOP_TRIGGERED = "STOP_TRIGGERED"


# ============================================================================
# PRODUCT & MARKET ATTRIBUTES
# ============================================================================

class ProductType(str, Enum):
    """Type of trading product."""
    SPOT = "SPOT"
    FUTURE = "FUTURE"


class ProductStatus(str, Enum):
    """Status of a trading product from Coinbase.
    
    - OPEN: Product is trading normally
    - CLOSED: Product is not available for trading
    - POST_ONLY: Only maker orders (post-only) are accepted
    - LIMIT_ONLY: Only limit orders are accepted
    """
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    POST_ONLY = "POST_ONLY"
    LIMIT_ONLY = "LIMIT_ONLY"


class ContractExpiryType(str, Enum):
    """Type of futures contract expiration.
    
    From Coinbase API: PERPETUAL, EXPIRING, UNKNOWN_CONTRACT_EXPIRY_TYPE
    """
    PERPETUAL = "PERPETUAL"
    EXPIRING = "EXPIRING"
    UNKNOWN_CONTRACT_EXPIRY_TYPE = "UNKNOWN_CONTRACT_EXPIRY_TYPE"


class ProductVenue(str, Enum):
    """Coinbase product venue accepted by transaction-summary filters."""

    CBE = "CBE"
    FCM = "FCM"


class FeeScheduleSource(str, Enum):
    """Origin of the exchange-rate values held by ``FeeManager``."""

    DEFAULT = "default"
    COINBASE = "coinbase"


class LiquidityAssumption(str, Enum):
    """Liquidity model used for pre-trade fee validation."""

    MAKER = "maker"
    TAKER = "taker"


class Direction(str, Enum):
    """Directional threshold comparisons for conditions.
    
    Used in price threshold and ratio evaluators.
    """
    ABOVE = "above"
    BELOW = "below"


class RoundingDirection(str, Enum):
    """Rounding direction for quantization operations.
    
    Used in price/size quantization to determine rounding strategy.
    """
    UP = "up"
    DOWN = "down"
    NEAREST = "nearest"


class PriceRoundingPolicy(str, Enum):
    """Named policy for normalizing exchange-bound limit prices.

    ``SIDE_CONSERVATIVE`` resolves to DOWN for BUY and UP for SELL.  The
    remaining values request an explicit arithmetic direction and keep that
    intent visible at each caller rather than embedding it as a magic string.
    """

    SIDE_CONSERVATIVE = "side_conservative"
    NEAREST = "nearest"
    UP = "up"
    DOWN = "down"


class FollowUpRevealDirection(str, Enum):
    """Direction strategy for follow-up orders after stealth order reveals/fills.
    
    Used to determine how follow-up stealth orders should be configured when
    a previous order transitions to the exchange or fills.
    
    - SAME: Create follow-up order with same side (BUY stays BUY, SELL stays SELL)
    - OPPOSITE: Flip the side (BUY becomes SELL, SELL becomes BUY)
    """
    SAME = "same"
    OPPOSITE = "opposite"


class StealthSpanCreationMode(str, Enum):
    """Hierarchy created by one declarative stealth-order span request."""

    INDEPENDENT_PARENTS = "independent_parents"
    PARENT_CHILDREN = "parent_children"


class StealthSpanSizeDistribution(str, Enum):
    """Weighting used to divide a span's total size across its rungs."""

    EQUAL = "equal"
    ASCENDING = "ascending"
    DESCENDING = "descending"
    PYRAMID = "pyramid"


class StealthSpanResultStatus(str, Enum):
    """Aggregate outcome of a non-atomic, resumable span creation request."""

    SUCCESS = "success"
    PARTIAL = "partial"
    ERROR = "error"


class StealthSpanOrderResultStatus(str, Enum):
    """Outcome for one deterministic rung in a span creation result."""

    CREATED = "created"
    EXISTING = "existing"
    FAILED = "failed"
    NOT_ATTEMPTED = "not_attempted"


class FollowUpKind(str, Enum):
    """Independent namespace for one terminal follow-up cause.

    Combined with the source placement ``client_order_id``, this is the durable
    decision identity. The same pair also names the disposable process-local
    claim. ``FILLED`` and ``CANCELLED`` remain independent namespaces.
    """

    FILLED = "filled"
    CANCELLED = "cancelled"


class TerminalFollowUpDecision(str, Enum):
    """First durable origination decision for one terminal source event."""

    CHILD_CREATED = "child_created"
    POLICY_DISABLED = "policy_disabled"
    OPERATOR_STOPPED = "operator_stopped"
    EXTERNAL_ORDER = "external_order"
    UNPROFITABLE = "unprofitable"
    REPLACEMENT_CAP_EXHAUSTED = "replacement_cap_exhausted"
    ROOT_MOVED = "root_moved"


class StealthMutationKind(str, Enum):
    """Kind of in-flight mutation against a single stealth order.

    Stealth orders may be mutated concurrently by independent paths:
    - The ticker-driven anchor reprice loop (background, REPRICE)
    - User-initiated "move REVEALED" actions from the dashboard (MOVE)
    - User-initiated return to hidden without repricing (REHIDE)

    Each kind has its own per-(kind, stealth_order_id) claim namespace in
    a :class:`core.orderbook.ClaimLedger`. A held MOVE claim must block a
    REPRICE or REHIDE attempt on the same order, and vice versa, to prevent
    double-cancellation of the exchange order.

    Unlike :class:`FollowUpKind`, stealth mutations are **repeatable** â€”
    a moved order may later be moved again, a repriced order may later be
    repriced again. Callers must release the claim with ``release`` after
    both success and failure paths; there is no terminal ``done`` state.
    """

    MOVE = "move"
    REPRICE = "reprice"
    REHIDE = "rehide"


class StealthMoveReason(str, Enum):
    """Why a REVEALED stealth order was moved.

    Persisted on the audit row so the move history is queryable by intent.
    """

    MANUAL_USER_MOVE = "manual_user_move"
    OPERATOR_REPRICE = "operator_reprice"


class RevealPricingPolicy(str, Enum):
    """Pricing policy for stealth order reveal.

    Determines what price to use when revealing a stealth order to the exchange.

    - CONFIGURED_LIMIT: Use the limit price specified at order creation. The
      caller has taken explicit responsibility for the price and may have
      chosen one that crosses the spread, so the order submits with
      ``post_only=False`` (taker semantics) and is fee-validated against the
      taker rate.
    - TOP_OF_BOOK: Use current best bid (BUY) or best ask (SELL) from ticker.
      Submitted with ``post_only=True`` so the order rests at the touch as
      a maker. On post-only rejection the reveal path retries with the price
      one tick safer (``next_safer_tick``); after exhausting retries the
      placement is surfaced and abandoned rather than silently demoted to
      a taker fill.
    - MIDPOINT: Use midpoint between current bid and ask. Same ``post_only``
      and retry semantics as TOP_OF_BOOK \u2014 the midpoint is between the
      touch quotes by construction so it should never cross.
    """
    CONFIGURED_LIMIT = "configured_limit"
    TOP_OF_BOOK = "top_of_book"
    MIDPOINT = "midpoint"

    def implies_post_only(self) -> bool:
        """Return ``True`` when this policy must submit with ``post_only=True``.

        Single source of truth for the policy \u2192 post_only mapping. Both the
        pre-flight feasibility check (which decides whether to charge maker
        or taker fees in the round-trip math) and the reveal-time submission
        path consult this so the two cannot drift.
        """
        return self in (RevealPricingPolicy.TOP_OF_BOOK, RevealPricingPolicy.MIDPOINT)


class RevealPriceSource(str, Enum):
    """Source of the price used when revealing a stealth order.
    
    Indicates how the submitted limit price was determined at reveal time.
    Used for audit trails and understanding reveal execution decisions.
    
    - CONFIGURED_LIMIT: Used original limit price from order creation (fallback or direct use)
    - TICKER_BEST_BID: Used best bid from ticker (BUY orders with TOP_OF_BOOK policy)
    - TICKER_BEST_ASK: Used best ask from ticker (SELL orders with TOP_OF_BOOK policy)
    - TICKER_MIDPOINT: Used midpoint between bid/ask (MIDPOINT policy)
    - UNAVAILABLE: Market data unavailable, fell back to configured limit
    """
    CONFIGURED_LIMIT = "configured_limit"
    TICKER_BEST_BID = "ticker_best_bid"
    TICKER_BEST_ASK = "ticker_best_ask"
    TICKER_MIDPOINT = "ticker_midpoint"
    UNAVAILABLE = "unavailable"


# ============================================================================
# STEALTH ORDER CONDITIONS
# ============================================================================

class RevealConditionType(str, Enum):
    """Type of condition that triggers stealth order reveal.
    
    - PRICE_THRESHOLD: Reveal when price crosses threshold
    - CUMULATIVE_VOLUME: Reveal when cumulative volume at price level reached
    - TIME_DELAY: Reveal after time delay (with optional jitter)
    - SPREAD: Reveal when bid-ask spread narrows below threshold
    - PRODUCT_RATIO: Reveal when ratio between two products meets threshold
    - COMPOSITE: Reveal when multiple conditions meet (AND/OR logic)
    """
    PRICE_THRESHOLD = "price"
    CUMULATIVE_VOLUME = "cumulative_volume"
    TIME_DELAY = "time_delay"
    SPREAD = "spread"
    PRODUCT_RATIO = "product_ratio"
    COMPOSITE = "composite"


class RevealConditionOperator(str, Enum):
    """Boolean operator for a composite reveal condition."""

    AND = "AND"
    OR = "OR"


class RevealSizingStrategyType(str, Enum):
    """Supported reveal-slice sizing policies for managed orders."""

    FIXED = "fixed"
    ADAPTIVE = "adaptive"
    TRANCHE = "tranche"


class StealthWakePurpose(str, Enum):
    """Reason the centralized stealth scheduler should reconsider an order."""

    CONDITION_HOLD = "condition_hold"
    TIME_DELAY = "time_delay"
    ADMISSION_RETRY = "admission_retry"
    ANCHOR_REPRICE = "anchor_reprice"
    COMPATIBILITY_RECHECK = "compatibility_recheck"


class MarketEventMode(str, Enum):
    """How the stealth scheduler may consume one market-event envelope."""

    NORMAL = "normal"
    STALE_INVALIDATION = "stale_invalidation"


class MarketContinuityCause(str, Enum):
    """Why ordered market continuity can no longer be proven."""

    AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL = (
        "aggregate_public_feed_blind_interval"
    )
    PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE = (
        "public_feed_continuity_observer_failure"
    )
    PUBLIC_TICKER_STRUCTURE_INVALID = "public_ticker_structure_invalid"
    PUBLIC_TICKER_QUEUE_LOSS = "public_ticker_queue_loss"
    STEALTH_MARKET_QUEUE_LOSS = "stealth_market_queue_loss"


class TickerPublicationDisposition(str, Enum):
    """Result of publishing one ticker through the stealth decision lane."""

    ACCEPTED = "accepted"
    STALE_INVALIDATION = "stale_invalidation"


class PublicTickerStructureFault(str, Enum):
    """Why a public ticker value cannot enter the ordered worker lane."""

    INVALID_EVENTS_CONTAINER = "invalid_events_container"
    INVALID_EVENT = "invalid_event"
    INVALID_TICKERS_CONTAINER = "invalid_tickers_container"
    INVALID_TICKER_ROW = "invalid_ticker_row"
    INVALID_PRODUCT_ID = "invalid_product_id"
    UNCONFIGURED_PRODUCT_ID = "unconfigured_product_id"


class PublicTickerQuoteFault(str, Enum):
    """Why individually finite public quote fields are unusable as a pair."""

    CROSSED_BID_ASK = "crossed_bid_ask"


# ============================================================================
# ANCHOR REPRICING POLICY
# ============================================================================

class RepricingReferenceSource(str, Enum):
    """Market reference used by ``anchor_repricing_policy`` to compute the
    target price each tick.

    - LAST_TRADE: Use the most recent trade price from the ticker.
    - MIDPOINT: Use ``(bid + ask) / 2``.
    - TOP_OF_BOOK: Use best bid for BUY orders, best ask for SELL orders.

    Persisted as a string in
    ``stealth_orders.anchor_repricing_policy_json -> 'reference_price_source'``.
    """
    LAST_TRADE = "last_trade"
    MIDPOINT = "midpoint"
    TOP_OF_BOOK = "top_of_book"


class RepricingDistanceType(str, Enum):
    """How ``target_distance`` / ``max_distance`` are interpreted.

    - PERCENT (``"P"``): Distance is a percentage of the reference price.
    - ABSOLUTE (``"A"``): Distance is in absolute price units.

    Single-letter codes are preserved for on-disk compatibility with the
    existing dashboard payload.
    """
    PERCENT = "P"
    ABSOLUTE = "A"


class RepricingUpdateMode(str, Enum):
    """How often the repricing loop evaluates a new target.

    - ADAPTIVE: Re-evaluate when the market moves (rate-limited by the min
      interval / max-per-hour throttles).
    - FIXED: Re-evaluate on a fixed cadence (``fixed_interval_seconds``).
    """
    ADAPTIVE = "adaptive"
    FIXED = "fixed"


# ============================================================================
# WEBSOCKET & EVENT TYPES
# ============================================================================

class WebSocketEventType(str, Enum):
    """Type of WebSocket event from message.
    
    - SNAPSHOT: Initial state page for orders/positions
    - UPDATE: Subsequent state update envelope
    - PATCH: Snapshot continuation or subsequent state update envelope
    """
    SNAPSHOT = "snapshot"
    UPDATE = "update"
    PATCH = "patch"


class UserFeedPhase(str, Enum):
    """Synchronization phase of the authenticated Coinbase user stream.

    Wire event kinds and order lifecycle statuses are intentionally separate
    from this connection-local reducer state.
    """

    AWAITING_SNAPSHOT = "awaiting_snapshot"
    BOOTSTRAPPING = "bootstrapping"
    LIVE = "live"
    DESYNCHRONIZED = "desynchronized"


class EventTriggerType(str, Enum):
    """Trigger categories for audit/event-stream payloads."""
    STEALTH_CONDITION = "stealth_condition"
    FOLLOW_UP = "follow_up"


class EventSourceChannel(str, Enum):
    """Named source channels for order_event_stream rows."""
    PLACEMENT_PRE_HOOK      = "placement_pre_hook"
    WS_USER                 = "ws_user"
    FILL_HOOK               = "fill_hook"
    REST_FILL               = "rest_fill"
    REST_SUBMIT             = "rest_submit"
    PLACEMENT_POST_HOOK     = "placement_post_hook"
    STEALTH_LIFECYCLE_OUTBOX = "stealth_lifecycle_outbox"
    ORDER_ENGINE_OPEN       = "order_engine_open_handler"
    ORDER_ENGINE_TERMINAL   = "order_engine_terminal_handler"


class EventStreamType(str, Enum):
    """Static event_type values written to order_event_stream.

    Dynamic values (e.g. ``stealth_<lifecycle_event>`` and ``order_<status>``)
    are derived from existing enums at runtime and are NOT listed here.
    """
    STEALTH_CONDITION_MET         = "stealth_condition_met"
    FILL_RECORDED                 = "fill_recorded"
    ORDER_SUBMITTED               = "order_submitted"
    STEALTH_REVEALED              = "stealth_revealed"
    STEALTH_FOLLOW_UP_CREATED     = "stealth_follow_up_created"


class ChannelType(str, Enum):
    """WebSocket channel subscription types.
    
    Public channels (no auth):
    - TICKER: Real-time price updates
    - LEVEL2: Order book updates
    - MARKET_TRADES: Trade execution data
    - CANDLES: OHLCV candle data
    - HEARTBEATS: Server heartbeat
    - STATUS: System status
    - TICKER_BATCH: Batched ticker updates
    
    Authenticated channels:
    - USER: Order and position updates
    - FUTURES_BALANCE_SUMMARY: Futures account balance
    
    Control messages:
    - SUBSCRIPTIONS: Subscription acknowledgment/change notification
    """
    # Public channels
    TICKER = "ticker"
    LEVEL2 = "level2"
    MARKET_TRADES = "market_trades"
    CANDLES = "candles"
    HEARTBEATS = "heartbeats"
    STATUS = "status"
    TICKER_BATCH = "ticker_batch"
    
    # Authenticated channels
    USER = "user"
    FUTURES_BALANCE_SUMMARY = "futures_balance_summary"
    
    # Control messages
    SUBSCRIPTIONS = "subscriptions"


class PublicFeedReplicaPhase(str, Enum):
    """Passive lifecycle state for one redundant public-feed worker."""

    NEVER_OPENED = "never_opened"
    OPEN = "open"
    CLOSED = "closed"


class PublicFeedObservationType(str, Enum):
    """Structured public-feed anomalies with no strategy authority."""

    INVALID_ENVELOPE = "public_feed_invalid_envelope"
    GENERATION_MISMATCH = "public_feed_generation_mismatch"
    INVALID_SEQUENCE = "public_feed_invalid_sequence"
    SEQUENCE_DUPLICATE = "public_feed_sequence_duplicate"
    SEQUENCE_GAP = "public_feed_sequence_gap"
    SEQUENCE_REGRESSION = "public_feed_sequence_regression"
    INVALID_HEARTBEAT_COUNTER = "public_feed_invalid_heartbeat_counter"
    HEARTBEAT_DUPLICATE = "public_feed_heartbeat_duplicate"
    HEARTBEAT_GAP = "public_feed_heartbeat_gap"
    HEARTBEAT_REGRESSION = "public_feed_heartbeat_regression"


class RiskManagementType(str, Enum):
    """Type of risk management for futures orders.
    
    From Coinbase API:
    - MANAGED_BY_FCM: Risk managed by FCM (broker)
    - MANAGED_BY_VENUE: Risk managed by exchange
    - UNKNOWN_RISK_MANAGEMENT_TYPE: Unknown management type
    """
    MANAGED_BY_FCM = "MANAGED_BY_FCM"
    MANAGED_BY_VENUE = "MANAGED_BY_VENUE"
    UNKNOWN_RISK_MANAGEMENT_TYPE = "UNKNOWN_RISK_MANAGEMENT_TYPE"


class StealthLifecycleEvent(str, Enum):
    """Fine-grained stealth order state-machine transition events.

    Provides a complete play-by-play audit trail of every stealth order from
    creation through final execution or failure. Stored in order_event_stream
    through the canonical state mutation and durable lifecycle outbox.

    State machine flow:
        CREATED
          â””â”€â–º CONDITION_WATCHING  (condition partially met, watching for hold duration)
                â””â”€â–º CONDITION_MET (condition fully confirmed, order TRIGGERED)
                      â””â”€â–º REVEAL_ATTEMPTED
                            â”œâ”€â–º PLACEMENT_BLOCKED  (pre-REST policy/hook block)     [retriable TRIGGERED]
                            â”œâ”€â–º REVEAL_FAILED      (rejected/acceptance uncertain)   [terminal ERROR]
                            â””â”€â–º REVEAL_SUCCEEDED   (slice placed on exchange books)
                                  â”œâ”€â–º FILL_RECEIVED (fill event arrived from exchange)
                                  â”œâ”€â–º EXECUTED      (all size filled)               [terminal]
                                  â””â”€â–º CANCELLED     (cancelled at any stage)        [terminal]

    Integration:
        Produced by StealthOrderManager as immutable evidence and committed in
        the same database transaction as canonical state. The owned dispatcher
        later projects the outbox row to audit tables without controlling trade
        execution.
    """
    CREATED            = "CREATED"             # create_stealth_order() persisted
    CONDITION_WATCHING = "CONDITION_WATCHING"  # condition first partially met â†’ PENDING
    CONDITION_RESET    = "CONDITION_RESET"     # condition cycle reset / returned to HIDDEN
    CONDITION_MET      = "CONDITION_MET"       # condition confirmed â†’ TRIGGERED
    REVEAL_ATTEMPTED   = "REVEAL_ATTEMPTED"    # slice placement about to be sent
    PLACEMENT_BLOCKED  = "PLACEMENT_BLOCKED"   # retriable pre-REST policy/hook block
    REVEAL_FAILED      = "REVEAL_FAILED"       # rejected or acceptance could not be proven
    REVEAL_SUCCEEDED   = "REVEAL_SUCCEEDED"    # slice confirmed placed on exchange
    FILL_RECEIVED      = "FILL_RECEIVED"       # fill event received for revealed slice
    EXECUTED           = "EXECUTED"            # all size executed
    CANCELLED          = "CANCELLED"           # order cancelled at any stage
    ERROR              = "ERROR"               # non-placement containment failure


# ============================================================================
# ORDER PROFIT TARGETS
# ============================================================================

class TargetMovementType(str, Enum):
    """How profit target is specified.
    
    - PERCENTAGE: As percentage (e.g., 0.004 = 0.4%)
    - ABSOLUTE: As absolute amount (e.g., $500)
    """
    PERCENTAGE = "P"       # As percentage (e.g., 0.004 = 0.4%)
    ABSOLUTE = "A"         # As absolute amount (e.g., $500)


# ============================================================================
# OPERATOR JSON-RPC PROTOCOL
# ============================================================================

class OperatorRpcMethod(str, Enum):
    """Supported version-one operator request methods.

    The JSON-RPC envelope supplies correlation and protocol framing. These
    values version the application method contract independently of JSON-RPC
    itself so a future incompatible operator API can coexist explicitly.
    """

    SESSION_BOOTSTRAP = "v1.session.bootstrap"
    RUNTIME_STATUS = "v1.runtime.status"
    RUNTIME_PAUSE = "v1.runtime.pause"
    RUNTIME_RESUME = "v1.runtime.resume"
    RUNTIME_SHUTDOWN = "v1.runtime.shutdown"
    STEALTH_LIFECYCLE_REQUEUE = "v1.audit.stealth_lifecycle.requeue"
    EXECUTION_QUARANTINE_REVIEW = "v1.audit.execution_quarantine.review"
    EXECUTION_QUARANTINE_RESOLVE = "v1.audit.execution_quarantine.resolve"
    STEALTH_LIST = "v1.stealth.list"
    STEALTH_EXPORT = "v1.stealth.export"
    STEALTH_IMPORT = "v1.stealth.import"
    STEALTH_CREATE = "v1.stealth.create"
    STEALTH_PLAN_SPAN = "v1.stealth.plan_span"
    STEALTH_CREATE_SPAN = "v1.stealth.create_span"
    STEALTH_CANCEL = "v1.stealth.cancel"
    STEALTH_REHIDE = "v1.stealth.rehide"
    STEALTH_REPRICE_NOW = "v1.stealth.reprice_now"
    STEALTH_MOVE_REVEALED = "v1.stealth.move_revealed"
    STEALTH_UPDATE_PRICE_CONDITION = "v1.stealth.update_price_condition"
    STEALTH_CLEAR_ALL = "v1.stealth.clear_all"
    STRATEGY_UPDATE_TARGET = "v1.strategy.update_target"
    STRATEGY_UPDATE_REPLACEMENT_LIMIT = (
        "v1.strategy.update_replacement_limit"
    )


class OperatorConnectionKind(str, Enum):
    """Authenticated operator transport principals."""

    TAILSCALE_BROWSER = "tailscale_browser"
    INTERNAL_HEALTH = "internal_health"


class OperatorNotificationMethod(str, Enum):
    """Server-originated JSON-RPC notification methods."""

    RUNTIME_PROJECTION = "v1.projection.runtime"
    STEALTH_ORDERS_PROJECTION = "v1.projection.stealth_orders"
    MARKET_TICKER = "v1.market.ticker"
    MARKET_SPREAD_SNAPSHOT = "v1.market.spread_snapshot"


class OperatorOutcome(str, Enum):
    """Application meaning of a successful JSON-RPC result."""

    SUCCEEDED = "succeeded"
    ACCEPTED_PENDING = "accepted_pending"
    PARTIAL = "partial"


class OperatorErrorReason(str, Enum):
    """Stable machine-readable reasons carried in JSON-RPC error data."""

    INVALID_PARAMS = "invalid_params"
    ENGINE_NOT_ADMITTING = "engine_not_admitting"
    NOT_FOUND = "not_found"
    PRECONDITION_FAILED = "precondition_failed"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
    OPERATION_FAILED = "operation_failed"
    INDETERMINATE = "indeterminate"


class OperatorRpcErrorCode(IntEnum):
    """JSON-RPC standard and reserved application error codes."""

    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    ENGINE_NOT_ADMITTING = -32001
    APPLICATION_REJECTED = -32002
    APPLICATION_FAILED = -32003
    APPLICATION_INDETERMINATE = -32004


# ============================================================================
# RUNTIME LIFECYCLE
# ============================================================================

class EngineState(str, Enum):
    """Engine lifecycle states for graceful shutdown / pause / restart.

    State machine (industry-standard quiesce-drain-stop model):

        STARTING --complete_startup()--> RUNNING
        STARTING --request_pause()-->    STARTING (pause latched)
        STARTING --complete_startup()--> PAUSED  (when pause latched)
        STARTING --request_shutdown()--> DRAINING --(drain)--> STOPPED
        RUNNING  --request_pause()-->     PAUSING  --> PAUSED
        PAUSED   --resume()-->            RUNNING
        RUNNING  --request_shutdown()-->  DRAINING --(drain)-->  STOPPED
        PAUSED   --request_shutdown()-->  DRAINING --(drain)-->  STOPPED

    Admission rules (what is accepted at each state):

        | State    | New orders | Cancellations | Fill processing | DB writes |
        | STARTING |    no      |     yes       |       yes       |    yes    |
        | RUNNING  |    yes     |     yes       |       yes       |    yes    |
        | PAUSING  |    no      |     yes       |       yes       |    yes    |
        | PAUSED   |    no      |     yes       |       yes       |    yes    |
        | DRAINING |    no      |     yes       |       yes       |    yes    |
        | STOPPED  |    no      |     no        |       no        |    no     |

    ``request_pause`` publishes PAUSING then PAUSED synchronously in one call;
    PAUSING is an instantaneous transition marker, not a drain phase. "Soft
    pause" stops *originating* new orders but keeps WS, fills, and
    cancellations active so existing positions remain manageable.
    """
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    DRAINING = "DRAINING"
    STOPPED = "STOPPED"


class AdmissionInterlockReason(str, Enum):
    """Typed non-lifecycle reasons that temporarily close origination."""

    PRIVATE_USER_FEED = "private_user_feed"


# ============================================================================
# HOTPOINT AUTO-REPLICATE
# ============================================================================

class HotpointPlacementPolicy(str, Enum):
    """Price-derivation policy for hotpoint auto-placed orders.

    Selected at trigger time. The auto-placed limit price is derived from the
    bucket and recent fills inside the bucket.
    """

    # Midpoint of the log-spaced bucket. Restart-safe and order-independent.
    WINDOW_CENTER = "WINDOW_CENTER"
    # Price of the most recent qualifying fill that contributed to the trigger.
    LAST_FILL = "LAST_FILL"
    # Arithmetic mean of qualifying fill prices in the trigger window.
    MEAN_OF_FILLS = "MEAN_OF_FILLS"


class HotpointFillSource(str, Enum):
    """Which fills feed the hotpoint detector.

    v1 ships with OWN_ORDERS only. Adding TAPE later is additive: a new
    subscriber pushes ticks into the same bucket ring buffer.
    """

    OWN_ORDERS = "OWN_ORDERS"
    TAPE = "TAPE"
