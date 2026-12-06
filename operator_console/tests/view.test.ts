// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import {
  createInitialConsoleState,
  reduceConsoleState,
} from "../src/console-state";
import { OperatorConsoleView } from "../src/view";
import { buildOperatorConsoleViewModel } from "../src/view-model";
import { makeBootstrap, makeRootOrder, makeStealthProjection } from "./fixtures";

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Missing test element ${selector}`);
  }
  return node;
}

beforeEach(() => {
  document.body.replaceChildren();
});

describe("operator console monitoring view", () => {
  it("preserves actionable strategy rows across equivalent live renders", () => {
    const order = makeRootOrder();
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([order]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });
    const selectedOrderIds: string[] = [];
    const root = document.createElement("div");
    document.body.append(root);
    const view = new OperatorConsoleView(root, {
      onSelectOrder: (clientOrderId) => {
        selectedOrderIds.push(clientOrderId);
      },
      onViewChange: () => undefined,
      onStrategyScopeChange: () => undefined,
      onStrategyQueryChange: () => undefined,
    });

    view.renderImmediately(buildOperatorConsoleViewModel(state));
    const row = requiredElement(root, ".strategy-row");
    view.renderImmediately(buildOperatorConsoleViewModel(state));

    expect(requiredElement(root, ".strategy-row")).toBe(row);
    row.click();
    expect(selectedOrderIds).toEqual([order.client_order_id]);
  });

  it("renders authoritative strategy, repricing, fee, and exposure details", () => {
    const order = makeRootOrder({
      status: "CANCELLED",
      revealed_size: 1,
      executed_size: 0,
      reveal_condition_json: {
        type: "price",
        direction: "above",
        price_threshold: 100_000,
        hold_duration_seconds: 5,
      },
      sizing_strategy_json: {
        type: "tranche",
        tranches: [0.25, 0.75],
        iceberg_mode: true,
      },
      anchor_repricing_policy_json: {
        enabled: true,
        reference_price_source: "top_of_book",
        distance_type: "A",
        target_distance: 10,
      },
      anchor_repricing_state_json: {},
      revealed_orders: [{ placement_success: true }],
    });
    const bootstrap = makeBootstrap();
    bootstrap.stealth_orders = makeStealthProjection([order]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
    Object.assign(bootstrap.dashboard_state.engine_status, {
      taker_fee_rate: 0.006,
      effective_fee_rate: 0.004,
      target_movement_factor: 1.2,
      fee_regime_factor: 1.1,
      volume_ratio: 0.8,
      overnight_margin_active: false,
      margin_window_type: "regular",
    });
    const state = reduceConsoleState(createInitialConsoleState(), {
      type: "bootstrap",
      result: bootstrap,
    });
    const root = document.createElement("div");
    document.body.append(root);
    const view = new OperatorConsoleView(root, {
      onSelectOrder: () => undefined,
      onViewChange: () => undefined,
      onStrategyScopeChange: () => undefined,
      onStrategyQueryChange: () => undefined,
    });

    view.renderImmediately(buildOperatorConsoleViewModel(state));

    expect(requiredElement(root, "#strategy-health-stats").textContent).toContain(
      "Unresolved exposure1",
    );
    expect(requiredElement(root, "#strategy-status-counts").textContent).toContain(
      "CANCEL PENDING 1",
    );
    expect(requiredElement(root, "#strategy-repricing-note").textContent).toContain(
      "3 reprices executed",
    );
    expect(requiredElement(root, "#fee-regime-stats").textContent).toContain(
      "Effective fee0.4%",
    );
    expect(requiredElement(root, "#selected-status").textContent).toBe(
      "CANCEL PENDING",
    );
    expect(requiredElement(root, "#strategy-facts").textContent).toContain(
      "Tranche sizing",
    );
    expect(requiredElement(root, "#strategy-facts").textContent).toContain(
      "Cancellation pending · unresolved exchange exposure",
    );
    expect(root.textContent).toContain(
      "Sole supported browser operator client",
    );
  });
});
