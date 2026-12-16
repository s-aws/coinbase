import type {
  DashboardLogEntry,
  DashboardState,
  ExecutionReconciliationHealth,
  OperatorStealthOrder,
  RuntimeStatus,
  SessionBootstrapResult,
  StealthLifecycleDeliveryHealth,
  StealthOrdersProjection,
} from "../src/protocol/generated/operator-api";

export const ROOT_CLIENT_ORDER_ID = "strategy-root";
export const CHILD_CLIENT_ORDER_ID = "strategy-child";

export function makeLifecycleHealth(): StealthLifecycleDeliveryHealth {
  return {
    worker_running: true,
    storage_available: true,
    status_counts: {
      PENDING: 0,
      LEASED: 0,
      RETRY: 0,
      DELIVERED: 4,
      QUARANTINED: 0,
    },
    total_undelivered: 0,
    oldest_undelivered_at: null,
    quarantines: [],
    last_success_at: "2026-12-01T10:00:00Z",
    last_error: null,
    captured_at: "2026-12-01T10:00:00Z",
  };
}

export function makeExecutionReconciliationHealth(): ExecutionReconciliationHealth {
  return {
    storage_available: true,
    blocking_count: 0,
    quarantines: [],
    last_error: null,
    captured_at: "2026-12-01T10:00:00Z",
  };
}

export function makeRuntime(): RuntimeStatus {
  return {
    engine_state: "RUNNING",
    is_admitting: true,
    is_stopping: false,
    startup_pause_pending: false,
    admission_interlocks: [],
    inflight: { placements: 1 },
    total_inflight: 1,
    lifecycle_delivery: makeLifecycleHealth(),
    execution_reconciliation: makeExecutionReconciliationHealth(),
    timestamp: "2026-12-01T10:00:00Z",
  };
}

export function makeRootOrder(
  overrides: Partial<OperatorStealthOrder> = {},
): OperatorStealthOrder {
  return {
    client_order_id: ROOT_CLIENT_ORDER_ID,
    parent_client_order_id: null,
    product_id: "BTC-USD",
    side: "BUY",
    total_size: 2,
    remaining_size: 1.5,
    executed_size: 0.5,
    status: "HIDDEN",
    reveal_condition_type: "PRICE",
    reveal_condition_json: { price_threshold: 90_000 },
    revealed_orders: [],
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...overrides,
  };
}

export function makeChildOrder(
  overrides: Partial<OperatorStealthOrder> = {},
): OperatorStealthOrder {
  return {
    client_order_id: CHILD_CLIENT_ORDER_ID,
    parent_client_order_id: ROOT_CLIENT_ORDER_ID,
    product_id: "BTC-USD",
    side: "BUY",
    total_size: 1,
    remaining_size: 1,
    executed_size: 0,
    status: "REVEALED",
    revealed_orders: [],
    created_at: "2026-12-01T09:30:00Z",
    updated_at: "2026-12-01T10:01:00Z",
    ...overrides,
  };
}

export function makeStealthProjection(
  orders: readonly OperatorStealthOrder[] = [makeRootOrder(), makeChildOrder()],
): StealthOrdersProjection {
  return {
    orders: Object.fromEntries(
      orders.map((order) => [order.client_order_id, order]),
    ),
    repricing_stats: {
      active_repricing_count: 1,
      total_reprices_executed: 3,
      breakdown_by_source: {
        last_trade: 1,
        midpoint: 2,
        top_of_book: 0,
      },
    },
    timestamp: "2026-12-01T10:00:00Z",
  };
}

export function makeLog(index: number): DashboardLogEntry {
  return {
    timestamp: new Date(Date.UTC(2026, 11, 1, 10, 0, index)).toISOString(),
    level: "INFO",
    message: `operator log ${index}`,
    context: {},
  };
}

export function makeDashboard(
  stealthOrders = makeStealthProjection().orders,
): DashboardState {
  const runtime = makeRuntime();
  return {
    orders: {},
    positions: {},
    stealth_orders: stealthOrders,
    engine_status: {
      running: true,
      engine_state: runtime.engine_state,
      threads_active: 3,
      event_queue_depth: 0,
      taker_fee_rate: null,
      effective_fee_rate: null,
      target_movement_factor: null,
      fee_regime_factor: null,
      volume_ratio: null,
      overnight_margin_active: null,
      margin_window_type: null,
      last_update: runtime.timestamp,
      is_admitting: runtime.is_admitting,
      is_stopping: runtime.is_stopping,
      startup_pause_pending: runtime.startup_pause_pending,
      admission_interlocks: runtime.admission_interlocks,
      inflight: runtime.inflight,
      total_inflight: runtime.total_inflight,
      lifecycle_delivery: runtime.lifecycle_delivery,
      execution_reconciliation: runtime.execution_reconciliation,
      timestamp: runtime.timestamp,
    },
    logs: [],
    market_metrics: {
      "BTC-USD": {
        price: 95_000,
        as_of: 1_796_120_000,
        windows: [],
      },
    },
  };
}

export function makeBootstrap(): SessionBootstrapResult {
  const stealthOrders = makeStealthProjection();
  return {
    outcome: "succeeded",
    protocol_version: 1,
    server_time: "2026-12-01T10:00:00Z",
    capabilities: {
      methods: ["v1.session.bootstrap", "v1.runtime.status"],
      notifications: [
        "v1.projection.runtime",
        "v1.projection.stealth_orders",
        "v1.market.ticker",
        "v1.market.spread_snapshot",
      ],
      client_notifications: false,
      batch_requests: false,
      generic_idempotent_replay: false,
    },
    runtime: makeRuntime(),
    products: {
      derivatives: [],
      spot: ["BTC-USD"],
      default_spot_product_id: "BTC-USD",
      metadata: {},
    },
    stealth_orders: stealthOrders,
    dashboard_state: makeDashboard(stealthOrders.orders),
  };
}
