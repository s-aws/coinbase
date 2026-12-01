import { describe, expect, it } from "vitest";

import {
  createInitialConsoleState,
  reduceConsoleState,
} from "../src/console-state";
import {
  buildOperatorConsoleViewModel,
  buildStrategyFamilies,
  MAX_EVIDENCE_ITEMS,
  MAX_NAVIGATION_ITEMS,
} from "../src/view-model";
import {
  makeBootstrap,
  makeChildOrder,
  makeRootOrder,
  makeStealthProjection,
  ROOT_CLIENT_ORDER_ID,
} from "./fixtures";

describe("operator console view model", () => {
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
