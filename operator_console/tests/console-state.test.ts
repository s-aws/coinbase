import { describe, expect, it } from "vitest";

import {
  createInitialConsoleState,
  MAX_CLIENT_LOGS,
  MAX_MARKET_PRODUCTS,
  reduceConsoleState,
} from "../src/console-state";
import {
  makeBootstrap,
  makeChildOrder,
  makeDashboard,
  makeLog,
  makeRootOrder,
  makeStealthProjection,
  ROOT_CLIENT_ORDER_ID,
} from "./fixtures";

describe("operator console state", () => {
  it("hydrates the authoritative bootstrap and selects an active root", () => {
    const bootstrap = makeBootstrap();
    bootstrap.dashboard_state.logs = Array.from({ length: 105 }, (_, index) =>
      makeLog(index),
    );

    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });

    expect(state.runtime?.engine_state).toBe("RUNNING");
    expect(state.selectedOrderId).toBe(ROOT_CLIENT_ORDER_ID);
    expect(state.dashboard?.logs).toHaveLength(MAX_CLIENT_LOGS);
    expect(state.dashboard?.logs[0]?.message).toBe("operator log 5");
    expect(state.market["BTC-USD"]?.price).toBe(95_000);
  });

  it("merges runtime and stealth projections without losing identity", () => {
    const bootstrapped = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: makeBootstrap(),
    });
    const orders = [
      makeRootOrder({ status: "EXECUTED" }),
      makeChildOrder({ status: "HIDDEN" }),
    ];
    const dashboard = makeDashboard(makeStealthProjection(orders).orders);
    dashboard.engine_status.engine_state = "PAUSED";
    dashboard.engine_status.is_admitting = false;

    const withRuntime = reduceConsoleState(bootstrapped, {
      type: "runtime-projection",
      state: dashboard,
      timestamp: "2026-12-01T10:02:00Z",
    });
    const projection = makeStealthProjection(orders);
    projection.timestamp = "2026-12-01T10:03:00Z";
    const withStealth = reduceConsoleState(withRuntime, {
      type: "stealth-projection",
      projection,
    });

    expect(withStealth.runtime?.engine_state).toBe("PAUSED");
    expect(withStealth.selectedOrderId).toBe(ROOT_CLIENT_ORDER_ID);
    expect(withStealth.stealth?.timestamp).toBe("2026-12-01T10:03:00Z");
  });

  it("keeps only the latest bounded set of market products", () => {
    let state = createInitialConsoleState();
    for (let index = 0; index < MAX_MARKET_PRODUCTS + 2; index += 1) {
      state = reduceConsoleState(state, {
        type: "ticker",
        notification: {
          ticker: {
            product_id: `PRODUCT-${index}`,
            source_product_id: `PRODUCT-${index}`,
            price: index,
            time: index,
            server_time_ms: index,
          },
          timestamp: "2026-12-01T10:00:00Z",
        },
      });
    }

    expect(state.marketOrder).toHaveLength(MAX_MARKET_PRODUCTS);
    expect(state.market["PRODUCT-0"]).toBeUndefined();
    expect(state.market["PRODUCT-1"]).toBeUndefined();
    expect(state.market[`PRODUCT-${MAX_MARKET_PRODUCTS + 1}`]?.price).toBe(
      MAX_MARKET_PRODUCTS + 1,
    );
  });
});
