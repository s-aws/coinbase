// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  RuntimeStatus,
  StealthClearAllResult,
} from "../src/protocol/generated/operator-api";
import { OperatorRpcError } from "../src/protocol/session";
import {
  StrategyCleanupController,
  type StrategyCleanupGateway,
} from "../src/strategy-cleanup";
import { StrategyCleanupView } from "../src/strategy-cleanup-view";
import {
  makeChildOrder,
  makeRootOrder,
  makeRuntime,
  makeStealthProjection,
} from "./fixtures";

const ROOT_ID = "10000000-0000-4000-8000-000000000001";
const CHILD_ID = "20000000-0000-4000-8000-000000000001";

class ViewGateway implements StrategyCleanupGateway {
  public calls = 0;
  public error: Error | null = null;

  public clearStealthOrders(): Promise<StealthClearAllResult> {
    this.calls += 1;
    if (this.error !== null) {
      return Promise.reject(this.error);
    }
    return Promise.resolve({
      outcome: "succeeded",
      rows_deleted: 2,
      in_memory_cancelled: 1,
      in_memory_cancel_failures: 0,
      message: "cleared",
    });
  }
}

function pausedRuntime(overrides: Partial<RuntimeStatus> = {}): RuntimeStatus {
  return {
    ...makeRuntime(),
    engine_state: "PAUSED",
    is_admitting: false,
    inflight: {},
    total_inflight: 0,
    ...overrides,
  };
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Missing test element ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Missing test button ${selector}`);
  }
  return node;
}

function requiredInput(root: ParentNode, selector: string): HTMLInputElement {
  const node = root.querySelector<HTMLInputElement>(selector);
  if (node === null) {
    throw new Error(`Missing test input ${selector}`);
  }
  return node;
}

function mount(gateway: ViewGateway) {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new StrategyCleanupController(gateway);
  const view = new StrategyCleanupView(root, {
    onReview: () => {
      controller.reviewClearAll();
    },
    onConfirmationChange: (value) => {
      controller.updateConfirmation(value);
    },
    onSubmit: () => {
      void controller.submitReviewed();
    },
    onCancelReview: () => {
      controller.cancelReview();
    },
    onDismissOutcome: () => {
      controller.dismissOutcome();
    },
  });
  controller.subscribe((state) => {
    view.render(state);
  });
  controller.updateContext({
    connectionReady: true,
    runtime: pausedRuntime(),
    stealth: makeStealthProjection([
      makeChildOrder({
        client_order_id: CHILD_ID,
        parent_client_order_id: ROOT_ID,
        revealed_size: 1,
        executed_size: 0,
        anchor_repricing_state_json: {
          active_placement_client_order_id: "placement-client-1",
          active_exchange_order_id: "exchange-order-1",
        },
      }),
      makeRootOrder({
        client_order_id: ROOT_ID,
        parent_client_order_id: null,
      }),
    ]),
  });
  view.render(controller.getState());
  return { controller, root };
}

function typeConfirmation(root: ParentNode, value: string): void {
  const input = requiredInput(root, "#cleanup-confirmation-input");
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function flushPromises(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

beforeEach(() => {
  document.body.replaceChildren();
});

describe("strategy cleanup view", () => {
  it("shows every frozen identity and requires the exact destructive phrase", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    requiredButton(root, "#cleanup-review-button").click();

    expect(gateway.calls).toBe(0);
    expect(requiredElement(root, "#cleanup-review").hidden).toBe(false);
    expect(requiredElement(root, "#cleanup-order-list").textContent).toContain(
      ROOT_ID,
    );
    expect(requiredElement(root, "#cleanup-order-list").textContent).toContain(
      CHILD_ID,
    );
    expect(requiredElement(root, "#cleanup-order-list").textContent).toContain(
      "Exchange order ID (venue evidence): exchange-order-1",
    );
    expect(requiredElement(root, "#cleanup-warnings").textContent).toContain(
      "deletes zero rows",
    );
    expect(requiredElement(root, "#cleanup-warnings").textContent).toContain(
      "never removes rows optimistically",
    );
    expect(requiredButton(root, "#cleanup-review-submit").disabled).toBe(true);

    typeConfirmation(root, "clear all");
    expect(requiredButton(root, "#cleanup-review-submit").disabled).toBe(true);
    typeConfirmation(root, "CLEAR ALL");
    expect(requiredButton(root, "#cleanup-review-submit").disabled).toBe(false);

    requiredButton(root, "#cleanup-review-submit").click();
    await flushPromises();

    expect(gateway.calls).toBe(1);
    expect(requiredElement(root, "#cleanup-outcome-title").textContent).toBe(
      "Clear All completed",
    );
  });

  it("disables review when offline or fully stopped and explains why", () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    controller.updateContext({
      ...controller.getState().context,
      connectionReady: false,
    });
    expect(requiredButton(root, "#cleanup-review-button").disabled).toBe(true);
    expect(requiredElement(root, "#cleanup-availability").textContent).toContain(
      "not live",
    );

    controller.updateContext({
      ...controller.getState().context,
      connectionReady: true,
      runtime: pausedRuntime({
        engine_state: "STOPPED",
        is_stopping: true,
      }),
    });
    expect(requiredButton(root, "#cleanup-review-button").disabled).toBe(true);
    expect(requiredElement(root, "#cleanup-availability").textContent).toContain(
      "fully stopped",
    );
  });

  it("renders blocked cancellation evidence without offering replay", async () => {
    const gateway = new ViewGateway();
    gateway.error = new OperatorRpcError({
      code: -32010,
      message: "Clear All precondition failed",
      data: {
        cleared: false,
        reason: "exchange cancellation remains pending",
        exchange_cancel_pending: true,
        in_memory_cancelled: 2,
        in_memory_cancel_failures: 0,
        retryable: true,
      },
    });
    const { root } = mount(gateway);
    requiredButton(root, "#cleanup-review-button").click();
    typeConfirmation(root, "CLEAR ALL");
    requiredButton(root, "#cleanup-review-submit").click();
    await flushPromises();

    expect(requiredElement(root, "#cleanup-outcome-title").textContent).toBe(
      "Clear All blocked; no rows deleted",
    );
    expect(
      requiredElement(root, "#cleanup-outcome-evidence").textContent,
    ).toContain("Exchange cancellation pending");
    expect(
      requiredElement(root, "#cleanup-outcome-evidence").textContent,
    ).toContain("Yes");
    expect(requiredElement(root, "#cleanup-outcome-detail").textContent).toContain(
      "Refresh authoritative projections",
    );
    expect(requiredElement(root, "#cleanup-review").hidden).toBe(true);
  });
});
