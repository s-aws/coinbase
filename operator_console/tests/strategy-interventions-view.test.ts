// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  StealthCancelResult,
  StealthMoveRevealedResult,
  StealthRehideResult,
  StealthRepriceNowResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  StrategyInterventionController,
  type StrategyInterventionGateway,
} from "../src/strategy-interventions";
import { StrategyInterventionView } from "../src/strategy-interventions-view";
import { makeChildOrder } from "./fixtures";

class ViewGateway implements StrategyInterventionGateway {
  public readonly cancelCalls: ParamsFor<"v1.stealth.cancel">[] = [];
  public readonly moveCalls: ParamsFor<"v1.stealth.move_revealed">[] = [];

  public cancelStealthOrder(
    params: ParamsFor<"v1.stealth.cancel">,
  ): Promise<StealthCancelResult> {
    this.cancelCalls.push(params);
    return Promise.resolve({
      outcome: "accepted_pending",
      client_order_id: params.client_order_id,
      accepted: true,
      exchange_cancel_pending: true,
      order: null,
      message: "Exchange cancellation pending.",
    });
  }

  public rehideStealthOrder(
    params: ParamsFor<"v1.stealth.rehide">,
  ): Promise<StealthRehideResult> {
    return Promise.resolve({
      outcome: "accepted_pending",
      client_order_id: params.client_order_id,
      accepted: true,
      message: "Rehide pending.",
    });
  }

  public repriceStealthOrderNow(
    params: ParamsFor<"v1.stealth.reprice_now">,
  ): Promise<StealthRepriceNowResult> {
    return Promise.resolve({
      outcome: "succeeded",
      client_order_id: params.client_order_id,
      processed: 1,
    });
  }

  public moveRevealedStealthOrder(
    params: ParamsFor<"v1.stealth.move_revealed">,
  ): Promise<StealthMoveRevealedResult> {
    this.moveCalls.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      client_order_id: params.client_order_id,
      old_exchange_order_id: "exchange-old",
      new_placement_client_order_id:
        "40000000-0000-4000-8000-000000000001",
      new_exchange_order_id: "exchange-new",
      new_submitted_price: params.new_limit_price,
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

function readyOrder() {
  return makeChildOrder({
    limit_price: 90_000,
    executed_size: 0,
    anchor_repricing_policy_json: { enabled: true },
    anchor_repricing_state_json: {
      active_placement_client_order_id: "placement-active",
      active_exchange_order_id: "exchange-active",
    },
  });
}

function mount(gateway: ViewGateway) {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new StrategyInterventionController(gateway);
  const view = new StrategyInterventionView(root, {
    onReview: (kind) => {
      controller.review(kind);
    },
    onMoveDraftChange: (field, value) => {
      controller.updateMoveDraft(field, value);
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
    engineState: "RUNNING",
    isAdmitting: true,
    selectedOrder: readyOrder(),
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

describe("strategy intervention view", () => {
  it("requires an explicit review before sending cancellation", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    requiredButton(root, '[data-intervention-kind="cancel"]').click();

    expect(gateway.cancelCalls).toHaveLength(0);
    expect(requiredElement(root, "#intervention-review").hidden).toBe(false);
    expect(requiredElement(root, "#intervention-review-id").textContent).toBe(
      "strategy-child",
    );

    requiredButton(root, "#intervention-review-submit").click();
    await flushPromises();

    expect(gateway.cancelCalls).toEqual([
      { client_order_id: "strategy-child" },
    ]);
    expect(requiredElement(root, "#intervention-outcome").hidden).toBe(false);
    expect(requiredElement(root, "#intervention-outcome-badge").textContent).toBe(
      "accepted pending",
    );
    expect(requiredElement(root, "#intervention-target-status").textContent).toBe(
      "REVEALED",
    );
  });

  it("reviews and submits the move fields shown to the operator", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);
    const price = requiredInput(root, "#intervention-move-price");
    const reason = requiredSelect(root, "#intervention-move-reason");
    const notes = requiredInput(root, "#intervention-move-notes");
    price.value = "89950.25";
    price.dispatchEvent(new Event("input", { bubbles: true }));
    notes.value = "Move closer";
    notes.dispatchEvent(new Event("input", { bubbles: true }));
    reason.value = "operator_reprice";
    reason.dispatchEvent(new Event("change", { bubbles: true }));

    requiredButton(root, '[data-intervention-kind="move"]').click();

    expect(requiredElement(root, "#intervention-review-request").textContent).toContain(
      "89,950.25",
    );
    expect(requiredElement(root, "#intervention-review-request").textContent).toContain(
      "Operator reprice",
    );
    expect(gateway.moveCalls).toHaveLength(0);

    requiredButton(root, "#intervention-review-submit").click();
    await flushPromises();

    expect(gateway.moveCalls).toEqual([
      {
        client_order_id: "strategy-child",
        new_limit_price: 89_950.25,
        reason: "operator_reprice",
        notes: "Move closer",
      },
    ]);
  });

  it("renders server eligibility without turning it into optimistic truth", () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    controller.updateContext({
      connectionReady: true,
      engineState: "PAUSED",
      isAdmitting: false,
      selectedOrder: readyOrder(),
    });

    expect(
      requiredButton(root, '[data-intervention-kind="cancel"]').disabled,
    ).toBe(false);
    expect(
      requiredButton(root, '[data-intervention-kind="rehide"]').disabled,
    ).toBe(true);
    expect(
      requiredElement(root, '[data-intervention-reason="rehide"]').textContent,
    ).toBe("This intervention requires RUNNING admission.");
  });
});
