import { describe, expect, it } from "vitest";

import {
  createInitialConsoleState,
  reduceConsoleState,
} from "../src/console-state";
import {
  anchorSummary,
  buildOperatorConsoleViewModel,
  buildStrategyFamilies,
  conditionSummary,
  exposureSummary,
  MAX_EVIDENCE_ITEMS,
  MAX_NAVIGATION_ITEMS,
  sizingSummary,
} from "../src/view-model";
import {
  makeBootstrap,
  makeChildOrder,
  makeRootOrder,
  makeStealthProjection,
  ROOT_CLIENT_ORDER_ID,
} from "./fixtures";

describe("operator console view model", () => {
  it("projects browser-independent public and private feed health", () => {
    const bootstrap = makeBootstrap();
    bootstrap.dashboard_state.engine_status.public_feed = {
      started: true,
      stopping: false,
      available: false,
      configured_connections: 3,
      owned_threads: 4,
      alive_threads: 3,
      replica_health: {
        configured_replicas: 3,
        opened_replicas: 3,
        connected_replicas: 0,
        fresh_heartbeat_replicas: 0,
      },
      continuity: {
        enabled: true,
        blind_after_seconds: 3,
        armed: true,
        last_evidence_age_seconds: 8.5,
      },
    };
    bootstrap.dashboard_state.engine_status.user_feed = {
      generation: 4,
      phase: "desynchronized",
      bootstrap_orders: 0,
      generation_inflight: 0,
      desynchronization_count: 2,
      last_desynchronization: { reason: "connection_closed" },
      queue_depth: 0,
      dispatcher_pending: 0,
      dispatcher_queues: 0,
      dispatcher_active_keys: 0,
    };
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const model = buildOperatorConsoleViewModel(state);

    expect(model.publicFeed).toEqual({
      label: "Public",
      status: "Blind",
      detail: "No fresh public market evidence for 8.5s",
      tone: "critical",
    });
    expect(model.privateFeed).toMatchObject({
      label: "Private",
      status: "Desynced",
      tone: "critical",
    });
  });

  it("names an execution quarantine instead of calling it reconnecting", () => {
    const bootstrap = makeBootstrap();
    bootstrap.dashboard_state.engine_status.user_feed = {
      generation: 5,
      phase: "desynchronized",
      bootstrap_orders: 0,
      generation_inflight: 0,
      desynchronization_count: 1,
      last_desynchronization: { reason: "snapshot_reconciliation_failed" },
      queue_depth: 0,
      dispatcher_pending: 0,
      dispatcher_queues: 0,
      dispatcher_active_keys: 0,
    };
    bootstrap.runtime.execution_reconciliation = {
      storage_available: true,
      blocking_count: 1,
      quarantines: [{
        client_order_id: "review-client-order",
        exchange_order_id: "exchange-order",
        product_id: "BTC-USD",
        side: "BUY",
        parent_status: "OPEN",
        stealth_status: "REVEALED",
        sync_status: "QUARANTINED",
        effect_status: "QUARANTINED",
        sync_reason: "VENUE_TERMS_REVISION",
        quarantine_reason:
          "Coinbase terms changed for an internally owned order",
        reviewable: true,
        review_blocker: null,
        updated_at: "2026-12-01T10:05:00Z",
      }],
      last_error: null,
      captured_at: "2026-12-01T10:05:00Z",
    };
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const model = buildOperatorConsoleViewModel(state);

    expect(model.privateFeed).toEqual({
      label: "Private",
      status: "Blocked",
      detail:
        "review-client-order: Coinbase terms changed for an internally owned order",
      tone: "critical",
    });
  });

  it("keeps a terminal root as the container for its active family", () => {
    const orders = [
      makeRootOrder({ status: "EXECUTED" }),
      makeChildOrder({ status: "REVEALED" }),
      makeChildOrder({
        client_order_id: "terminal-child",
        status: "CANCELLED",
      }),
    ];
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection(orders);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const model = buildOperatorConsoleViewModel(state);

    expect(model.strategies.activeFamilies).toBe(1);
    expect(model.strategies.items.map((item) => item.clientOrderId)).toEqual([
      ROOT_CLIENT_ORDER_ID,
      "strategy-child",
      "terminal-child",
    ]);
    expect(model.strategies.items[0]?.depth).toBe(0);
    expect(model.strategies.items[0]?.childCount).toBe(2);
  });

  it("keeps terminal unresolved exposure visible as cancellation pending", () => {
    const root = makeRootOrder({
      status: "CANCELLED",
      revealed_size: 1,
      executed_size: 0,
      anchor_repricing_state_json: {},
      revealed_orders: [{ placement_success: true }],
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([root]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const model = buildOperatorConsoleViewModel(state);

    expect(model.strategies.activeFamilies).toBe(1);
    expect(model.strategies.items[0]).toMatchObject({
      clientOrderId: ROOT_CLIENT_ORDER_ID,
      status: "CANCEL PENDING",
      active: true,
    });
    expect(model.selectedStrategy).toMatchObject({
      displayStatus: "CANCEL PENDING",
      exposureSummary: "Cancellation pending · unresolved exchange exposure",
    });
  });

  it("summarizes persisted historical policies without admitting them for creation", () => {
    const historical = makeRootOrder({
      reveal_condition_type: "CUMULATIVE_VOLUME",
      reveal_condition_json: {
        type: "cumulative_volume",
        product_id: "BTC-USD",
        price_level: 91_000,
        volume_threshold: 12,
        lookback_seconds: 60,
      },
      sizing_strategy_json: {
        type: "adaptive",
        base_size: 0.2,
        reveal_multiplier: 1.5,
        max_reveal_percentage: 25,
        volume_window: 30,
      },
      anchor_repricing_policy_json: {
        enabled: true,
        reference_price_source: "midpoint",
        distance_type: "P",
        target_distance: 0.01,
        max_distance: 0.05,
        update_mode: "fixed",
        fixed_interval_seconds: 60,
      },
      anchor_repricing_state_json: {
        next_reprice_at: "2026-12-01T10:30:00Z",
      },
    });

    expect(conditionSummary(historical)).toContain(
      "Historical cumulative volume",
    );
    expect(conditionSummary(historical)).toContain("lookback 60s");
    expect(sizingSummary(historical)).toContain("Historical adaptive sizing");
    expect(sizingSummary(historical)).toContain("window 30s");
    expect(anchorSummary(historical)).toContain("Anchor midpoint");
    expect(anchorSummary(historical)).toContain("target 1%");
    expect(exposureSummary(historical)).toBe(
      "Active automation · no projected exchange exposure",
    );
  });

  it("projects bounded per-order anchor repricing activity", () => {
    const root = makeRootOrder({
      anchor_repricing_policy_json: {
        enabled: true,
        reference_price_source: "midpoint",
      },
      anchor_repricing_state_json: {
        current_logical_limit_price: 90_000,
        active_exchange_price: 90_005,
        last_reprice_at: "2026-12-01T10:00:00Z",
        next_reprice_at: "2026-12-01T10:05:00Z",
        reprice_reason: "reference_price_updated",
        reprice_history: [
          "2026-12-01T09:55:00Z",
          "2026-12-01T10:00:00Z",
        ],
        last_reference_source: "midpoint",
        last_reference_price: 90_900,
      },
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([root]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const selected = buildOperatorConsoleViewModel(state).selectedStrategy;

    expect(selected?.anchorActivity).toEqual({
      status: "SCHEDULED",
      tone: "positive",
      successfulReprices: 2,
      lastRepriceAt: "2026-12-01T10:00:00Z",
      nextRepriceAt: "2026-12-01T10:05:00Z",
      currentLogicalLimitPrice: 90_000,
      activeExchangePrice: 90_005,
      lastReferenceSource: "midpoint",
      lastReferencePrice: 90_900,
      latestReason: "reference_price_updated",
      profitabilityBlockReason: null,
      pendingRearmRequestedAt: null,
      pendingRearmDesiredLimitPrice: null,
    });
    expect(selected?.evidence).toContainEqual(
      expect.objectContaining({
        timestamp: "2026-12-01T10:00:00Z",
        title: "Latest successful anchor reprice",
      }),
    );
  });

  it("classifies current anchor decisions without stale-block false positives", () => {
    const activityStatus = (
      policy: Readonly<Record<string, unknown>> | null,
      anchorState: Readonly<Record<string, unknown>>,
    ): string | undefined => {
      const root = makeRootOrder({
        anchor_repricing_policy_json: policy,
        anchor_repricing_state_json: anchorState,
      });
      const bootstrap = makeBootstrap();
      bootstrap.stealth_orders = makeStealthProjection([root]);
      bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
      const state = reduceConsoleState(createInitialConsoleState(), {
        type: "bootstrap",
        result: bootstrap,
      });
      return buildOperatorConsoleViewModel(state).selectedStrategy
        ?.anchorActivity.status;
    };

    expect(
      activityStatus(
        { enabled: true },
        {
          next_reprice_at: "2026-12-01T10:05:00Z",
          reprice_reason: "reference_price_updated",
          last_profitability_block_reason: "stale prior block",
        },
      ),
    ).toBe("SCHEDULED");
    expect(
      activityStatus(
        { enabled: true },
        {
          next_reprice_at: "2026-12-01T10:05:00Z",
          reprice_reason: "blocked_unprofitable",
        },
      ),
    ).toBe("BLOCKED");
    expect(
      activityStatus(
        { enabled: true },
        {
          reprice_reason: "blocked_unprofitable",
          pending_rearm: { requested_at: "2026-12-01T10:02:00Z" },
        },
      ),
    ).toBe("REARMING");
    expect(
      activityStatus(
        { enabled: true },
        {
          next_reprice_at: "2026-12-01T10:05:00Z",
          pending_rearm: { return_to_hidden: false },
        },
      ),
    ).toBe("NOT SCHEDULED");
    expect(activityStatus({ enabled: true }, {})).toBe("NOT SCHEDULED");
    expect(activityStatus(null, {})).toBe("DISABLED");
  });

  it("projects strategy, repricing, and fee-regime monitoring", () => {
    const root = makeRootOrder({
      status: "CANCELLED",
      revealed_size: 1,
      executed_size: 0,
      anchor_repricing_state_json: {},
      revealed_orders: [{ placement_success: true }],
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = {
      ...makeStealthProjection([root]),
      repricing_stats: {
        active_repricing_count: 2,
        total_reprices_executed: 9,
        breakdown_by_source: {
          last_trade: 3,
          midpoint: 4,
          top_of_book: 2,
        },
      },
    };
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    Object.assign(bootstrap.dashboard_state.engine_status, {
      taker_fee_rate: 0.006,
      effective_fee_rate: 0.004,
      target_movement_factor: 1.2,
      fee_regime_factor: 1.1,
      volume_ratio: 0.8,
      overnight_margin_active: true,
      margin_window_type: "overnight",
    });
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const overview = buildOperatorConsoleViewModel(state).overview;

    expect(overview).toMatchObject({
      activeLogicalOrderCount: 1,
      unresolvedExposureCount: 1,
      statusCounts: [{ status: "CANCEL PENDING", count: 1 }],
      repricing: {
        activeCount: 2,
        totalExecuted: 9,
        lastTradeCount: 3,
        midpointCount: 4,
        topOfBookCount: 2,
      },
      feeRegime: {
        effectiveFeeRate: 0.004,
        takerFeeRate: 0.006,
        targetMovementFactor: 1.2,
        feeRegimeFactor: 1.1,
        volumeRatio: 0.8,
        overnightMarginActive: true,
        marginWindowType: "overnight",
      },
    });
  });

  it("makes orphaned children visible and applies scope plus search", () => {
    const orphan = makeChildOrder({
      client_order_id: "orphan-child",
      parent_client_order_id: "missing-root",
      product_id: "ETH-USD",
      status: "EXECUTED",
    });
    const families = buildStrategyFamilies({ [orphan.client_order_id]: orphan });

    expect(families).toHaveLength(1);
    expect(families[0]?.orphaned).toBe(true);

    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([orphan]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    let state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });
    state = reduceConsoleState(state, {
      type: "set-strategy-scope",
      scope: "all",
    });
    state = reduceConsoleState(state, {
      type: "set-strategy-query",
      query: "eth-usd",
    });

    const model = buildOperatorConsoleViewModel(state);
    expect(model.strategies.items[0]).toMatchObject({
      clientOrderId: "orphan-child",
      orphaned: true,
      depth: 0,
    });
  });

  it("shows placement client IDs and labels exchange IDs only as evidence", () => {
    const root = makeRootOrder({
      revealed_orders: [
        {
          placement_client_order_id: "placement-1",
          order_id: "exchange-1",
          placement_success: true,
          status: "OPEN",
          timestamp: "2026-12-01T10:01:00Z",
        },
      ],
      anchor_repricing_state_json: {
        active_placement_client_order_id: "placement-1",
        active_exchange_order_id: "exchange-1",
      },
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([root]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    bootstrap.dashboard_state.orders["placement-1"] = {
      client_order_id: "placement-1",
      order_id: "exchange-2",
      status: "FILLED",
      filled_size: 0.5,
      size: 0.5,
      updated_at: "2026-12-01T10:02:00Z",
    };
    bootstrap.dashboard_state.orders.unrelated = {
      client_order_id: "exchange-1",
      order_id: "not-related",
      status: "OPEN",
    };
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const selected = buildOperatorConsoleViewModel(state).selectedStrategy;

    expect(selected?.activePlacementClientOrderId).toBe("placement-1");
    expect(selected?.activeExchangeOrderId).toBe("exchange-1");
    expect(selected?.evidence.some((item) => item.detail.includes("client placement-1"))).toBe(
      true,
    );
    expect(selected?.evidence.some((item) => item.detail.includes("exchange exchange-2"))).toBe(
      true,
    );
    expect(selected?.evidence.some((item) => item.detail.includes("not-related"))).toBe(
      false,
    );
  });

  it("bounds navigation and execution evidence", () => {
    const manyOrders = Array.from(
      { length: MAX_NAVIGATION_ITEMS + 5 },
      (_, index) =>
        makeRootOrder({
          client_order_id: `root-${index.toString().padStart(3, "0")}`,
          status: "HIDDEN",
          updated_at: new Date(
            Date.UTC(2026, 11, 1, 10, 0, index),
          ).toISOString(),
        }),
    );
    const revealEvents = Array.from(
      { length: MAX_EVIDENCE_ITEMS + 10 },
      (_, index) => ({
        placement_client_order_id: `placement-${index}`,
        order_id: `exchange-${index}`,
        placement_success: true,
        timestamp: new Date(
          Date.UTC(2026, 11, 1, 11, 0, index),
        ).toISOString(),
      }),
    );
    manyOrders[0] = makeRootOrder({
      client_order_id: "root-000",
      status: "HIDDEN",
      revealed_orders: revealEvents,
      updated_at: "2026-12-01T12:00:00Z",
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection(manyOrders);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    const model = buildOperatorConsoleViewModel(state);

    expect(model.strategies.items).toHaveLength(MAX_NAVIGATION_ITEMS);
    expect(model.strategies.hiddenItems).toBe(5);
    expect(model.selectedStrategy?.evidence).toHaveLength(MAX_EVIDENCE_ITEMS);
  });
});
