// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  StealthUpdatePriceConditionResult,
  StrategyUpdateReplacementLimitResult,
  StrategyUpdateTargetResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  StrategyMaintenanceController,
  type StrategyMaintenanceGateway,
} from "../src/strategy-maintenance";
import { StrategyMaintenanceView } from "../src/strategy-maintenance-view";
import { makeRootOrder } from "./fixtures";

class ViewGateway implements StrategyMaintenanceGateway {
  public readonly targetCalls: ParamsFor<"v1.strategy.update_target">[] = [];
  public readonly replacementCalls: ParamsFor<"v1.strategy.update_replacement_limit">[] = [];
  public readonly priceCalls: ParamsFor<"v1.stealth.update_price_condition">[] = [];

  public updateStrategyTarget(
    params: ParamsFor<"v1.strategy.update_target">,
  ): Promise<StrategyUpdateTargetResult> {
    this.targetCalls.push(params);
    return Promise.resolve({ outcome: "succeeded", ...params });
  }

  public updateStrategyReplacementLimit(
    params: ParamsFor<"v1.strategy.update_replacement_limit">,
  ): Promise<StrategyUpdateReplacementLimitResult> {
    this.replacementCalls.push(params);
    return Promise.resolve({ outcome: "succeeded", ...params });
  }

  public updateStealthPriceCondition(
    params: ParamsFor<"v1.stealth.update_price_condition">,
  ): Promise<StealthUpdatePriceConditionResult> {
    this.priceCalls.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      client_order_id: params.client_order_id,
      price_threshold: params.price_threshold,
      hold_duration_seconds: params.hold_duration_seconds ?? null,
      affected_conditions: {
        [params.client_order_id]: { type: "price" },
      },
    });
  }
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Missing test element ${selector}`);
  }
  return node;
}

function requiredButton(root: ParentNode, selector: string): HTMLButtonElement {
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

function requiredSelect(root: ParentNode, selector: string): HTMLSelectElement {
  const node = root.querySelector<HTMLSelectElement>(selector);
  if (node === null) {
    throw new Error(`Missing test select ${selector}`);
  }
  return node;
}

function readyRoot() {
  return makeRootOrder({
    target_movement: 1.5,
    target_movement_type: "P",
    max_order_replacements: 3,
    reveal_condition_type: "PRICE",
    reveal_condition_json: {
      type: "price",
      price_threshold: 90_000,
      hold_duration_seconds: 2,
    },
  });
}

function mount(gateway: ViewGateway) {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new StrategyMaintenanceController(gateway);
  const view = new StrategyMaintenanceView(root, {
    onDraftChange: (field, value) => {
      controller.updateDraft(field, value);
    },
    onReview: (kind) => {
      controller.review(kind);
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
    engineState: "PAUSED",
    rootOrder: readyRoot(),
  });
  view.render(controller.getState());
  return { controller, root };
}

async function flushPromises(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

beforeEach(() => {
  document.body.replaceChildren();
});

describe("strategy maintenance view", () => {
  it("requires review and submits the target fields shown to the operator", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);
    const movement = requiredInput(root, "#maintenance-target-movement");
    movement.value = "2.75";
    movement.dispatchEvent(new Event("input", { bubbles: true }));
    const type = requiredSelect(root, "#maintenance-target-type");
    type.value = "A";
    type.dispatchEvent(new Event("change", { bubbles: true }));

    requiredButton(root, '[data-maintenance-kind="target"]').click();

    expect(gateway.targetCalls).toHaveLength(0);
    expect(requiredElement(root, "#maintenance-review").hidden).toBe(false);
    expect(requiredElement(root, "#maintenance-review-id").textContent).toBe(
      "strategy-root",
    );
    expect(
      requiredElement(root, "#maintenance-review-request").textContent,
    ).toBe("2.75 (A)");
    expect(movement.disabled).toBe(true);

    requiredButton(root, "#maintenance-review-submit").click();
    await flushPromises();

    expect(gateway.targetCalls).toEqual([
      {
        parent_client_order_id: "strategy-root",
        target_movement: 2.75,
        target_movement_type: "A",
      },
    ]);
    expect(requiredElement(root, "#maintenance-outcome").hidden).toBe(false);
    expect(requiredElement(root, "#maintenance-outcome-badge").textContent).toBe(
      "succeeded",
    );
  });

  it("keeps maintenance enabled while paused and disables price edits for a non-price root", () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    expect(
      requiredButton(root, '[data-maintenance-kind="replacement"]').disabled,
    ).toBe(false);

    controller.updateContext({
      connectionReady: true,
      engineState: "PAUSED",
      rootOrder: makeRootOrder({
        target_movement: 1,
        target_movement_type: "P",
        max_order_replacements: 2,
        reveal_condition_type: "TIME_DELAY",
        reveal_condition_json: { type: "time_delay", delay_seconds: 30 },
      }),
    });

    expect(
      requiredButton(root, '[data-maintenance-kind="price"]').disabled,
    ).toBe(true);
    expect(
      requiredElement(root, '[data-maintenance-reason="price"]').textContent,
    ).toBe("This root does not use a price reveal condition.");
  });

  it("shows exact price-condition review without changing the projected root", async () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    const threshold = requiredInput(root, "#maintenance-price-threshold");
    threshold.value = "90500";
    threshold.dispatchEvent(new Event("input", { bubbles: true }));
    const hold = requiredInput(root, "#maintenance-hold-duration");
    hold.value = "";
    hold.dispatchEvent(new Event("input", { bubbles: true }));

    requiredButton(root, '[data-maintenance-kind="price"]').click();
    expect(
      requiredElement(root, "#maintenance-review-request").textContent,
    ).toContain("threshold 90500 · hold none");
    requiredButton(root, "#maintenance-review-submit").click();
    await flushPromises();

    expect(gateway.priceCalls).toEqual([
      {
        client_order_id: "strategy-root",
        price_threshold: 90_500,
        hold_duration_seconds: null,
      },
    ]);
    expect(
      controller.getState().context.rootOrder?.reveal_condition_json,
    ).toMatchObject({ price_threshold: 90_000 });
  });
});
