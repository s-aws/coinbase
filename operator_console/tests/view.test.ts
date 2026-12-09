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
  it("renders browser, public, and private health independently", () => {
    const bootstrap = makeBootstrap();
    bootstrap.dashboard_state.engine_status.public_feed = {
      started: true,
      stopping: false,
      available: true,
      configured_connections: 3,
      owned_threads: 4,
      alive_threads: 4,
      replica_health: {
        configured_replicas: 3,
        opened_replicas: 3,
        connected_replicas: 2,
        fresh_heartbeat_replicas: 2,
      },
      continuity: {
        enabled: true,
        blind_after_seconds: 3,
        armed: true,
        last_evidence_age_seconds: 0.2,
      },
    };
    bootstrap.dashboard_state.engine_status.user_feed = {
      generation: 7,
      phase: "awaiting_snapshot",
      bootstrap_orders: 0,
      generation_inflight: 0,
      desynchronization_count: 1,
      last_desynchronization: null,
      queue_depth: 0,
      dispatcher_pending: 0,
      dispatcher_queues: 0,
      dispatcher_active_keys: 0,
    };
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

    expect(requiredElement(root, "#connection-badge").textContent).toContain(
      "Browser",
    );
    expect(requiredElement(root, "#public-feed-badge").textContent).toContain(
      "Public · Live",
    );
    expect(requiredElement(root, "#private-feed-badge").textContent).toContain(
      "Private · Syncing",
    );
  });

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

  it("keeps anchor details open across equivalent live renders", () => {
    const order = makeRootOrder({
      anchor_repricing_policy_json: {
        enabled: true,
        reference_price_source: "midpoint",
        distance_type: "P",
        target_distance: 0.01,
        max_distance: 0.1,
        update_mode: "fixed",
        fixed_interval_seconds: 300,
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
    bootstrap.stealth_orders = makeStealthProjection([order]);
    bootstrap.dashboard_state.stealth_orders = bootstrap.stealth_orders.orders;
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
    const details = requiredElement(
      root,
      "#anchor-activity-details",
    ) as HTMLDetailsElement;
    details.open = true;

    expect(requiredElement(root, "#strategy-facts").textContent).toContain(
      "SCHEDULED",
    );
    expect(requiredElement(root, "#strategy-facts").textContent).toContain(
      "2 recent successes",
    );
    expect(details.textContent).toContain("Current logical limit");
    expect(details.textContent).toContain("Active venue limit");
    expect(details.textContent).toContain("midpoint");
    expect(details.textContent).toContain("reference price updated");
    expect(requiredElement(root, "#evidence-list").textContent).toContain(
      "Latest successful anchor reprice",
    );

    view.renderImmediately(buildOperatorConsoleViewModel(state));

    expect(requiredElement(root, "#anchor-activity-details")).toBe(details);
    expect(details.open).toBe(true);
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
