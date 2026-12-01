// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  CreateOrderParams,
  CreateSpanParams,
  StealthCreateResult,
  StealthCreateSpanResult,
  StealthPlanSpanResult,
  StealthSpanPlannedOrder,
} from "../src/protocol/generated/operator-api";
import { OperatorOutcomeUnknownError } from "../src/protocol/session";
import {
  StrategyComposerController,
  type StrategyComposerGateway,
} from "../src/strategy-composer";
import { StrategyComposerView } from "../src/strategy-composer-view";

const REVIEW_ID = "10000000-0000-4000-8000-000000000001";

class ViewGateway implements StrategyComposerGateway {
  public readonly plans: CreateSpanParams[] = [];
  public readonly singles: CreateOrderParams[] = [];
  public readonly spans: CreateSpanParams[] = [];
  public singleError: Error | null = null;

  public planStealthSpan(
    params: CreateSpanParams,
  ): Promise<StealthPlanSpanResult> {
    this.plans.push(params);
    const orders = Array.from({ length: params.order_count }, (_, index) => ({
      index,
      client_order_id: `20000000-0000-4000-8000-${String(index + 1).padStart(12, "0")}`,
      parent_order_id: null,
      product_id: params.product_id,
      side: params.side,
      size: params.total_size / params.order_count,
      price:
        params.side === "BUY"
          ? params.start_price - params.price_step * index
          : params.start_price + params.price_step * index,
      reveal_condition: params.reveal_condition,
      anchor_repricing_policy: { enabled: false },
    })) as [StealthSpanPlannedOrder, ...StealthSpanPlannedOrder[]];
    return Promise.resolve({
      outcome: "succeeded",
      span: {
        span_id: params.span_id,
        creation_mode: params.creation_mode,
        size_distribution: params.size_distribution,
        requested_count: params.order_count,
        requested_total_size: params.total_size,
        effective_total_size: params.total_size,
        orders,
      },
    });
  }

  public createStealthOrder(
    params: CreateOrderParams,
  ): Promise<StealthCreateResult> {
    this.singles.push(params);
    if (this.singleError !== null) {
      return Promise.reject(this.singleError);
    }
    return Promise.resolve({
      outcome: "succeeded",
      client_order_id: params.client_order_id,
      order: null,
    });
  }

  public createStealthSpan(
    params: CreateSpanParams,
  ): Promise<StealthCreateSpanResult> {
    this.spans.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      span: {
        span_id: params.span_id,
        status: "success",
        creation_mode: params.creation_mode,
        size_distribution: params.size_distribution,
        requested_count: params.order_count,
        requested_total_size: params.total_size,
        effective_total_size: params.total_size,
        created_count: params.order_count,
        existing_count: 0,
        failed_count: 0,
        orders: [],
      },
    } as StealthCreateSpanResult);
  }
}

function requiredElement(root: ParentNode, selector: string): Element {
  const node = root.querySelector(selector);
  if (node === null) {
    throw new Error(`Missing test element ${selector}`);
  }
  return node;
}

function requiredButton(root: ParentNode, selector: string): HTMLButtonElement {
  const node = requiredElement(root, selector);
  if (!(node instanceof HTMLButtonElement)) {
    throw new Error(`Expected a button for ${selector}`);
  }
  return node;
}

function requiredSelect(root: ParentNode, selector: string): HTMLSelectElement {
  const node = requiredElement(root, selector);
  if (!(node instanceof HTMLSelectElement)) {
    throw new Error(`Expected a select for ${selector}`);
  }
  return node;
}

function requiredForm(root: ParentNode, selector: string): HTMLFormElement {
  const node = requiredElement(root, selector);
  if (!(node instanceof HTMLFormElement)) {
    throw new Error(`Expected a form for ${selector}`);
  }
  return node;
}

function updateControl(
  root: ParentNode,
  field: string,
  value: string,
): void {
  const control = requiredElement(
    root,
    `[data-composer-field="${field}"]`,
  );
  if (!(control instanceof HTMLInputElement) && !(control instanceof HTMLSelectElement)) {
    throw new Error(`Expected an input or select for ${field}`);
  }
  control.value = value;
  control.dispatchEvent(
    new Event(control instanceof HTMLSelectElement ? "change" : "input", {
      bubbles: true,
    }),
  );
}

async function flushPromises(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

function mount(
  gateway: ViewGateway,
): {
  readonly root: HTMLElement;
  readonly controller: StrategyComposerController;
} {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new StrategyComposerController(gateway, () => REVIEW_ID);
  controller.updateEnvironment({
    productIds: ["BTC-USD"],
    defaultProductId: "BTC-USD",
    connectionReady: true,
    engineState: "RUNNING",
    isAdmitting: true,
  });
  const view = new StrategyComposerView(root, {
    onFieldChange: (field, value) => {
      controller.updateDraftField(field, value);
    },
    onReview: () => {
      void controller.review();
    },
    onSubmit: () => {
      void controller.submitReviewed();
    },
    onResume: () => {
      void controller.resumePartialSpan();
    },
    onEdit: () => {
      controller.editReviewed();
    },
    onStartNew: () => {
      controller.startNew();
    },
  });
  controller.subscribe((state) => {
    view.render(state);
  });
  view.render(controller.getState());
  return { root, controller };
}

beforeEach(() => {
  document.body.replaceChildren();
});

describe("strategy composer view", () => {
  it("plans and renders a span before enabling its exact submission", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    requiredButton(root, '[data-composer-mode="span"]').click();
    updateControl(root, "totalSize", "0.03");
    updateControl(root, "spanStartPrice", "90000");
    updateControl(root, "spanPriceStep", "100");
    updateControl(root, "spanOrderCount", "3");
    updateControl(root, "priceThreshold", "90000");

    const sizing = requiredSelect(
      root,
      '[data-composer-field="sizingType"]',
    );
    expect(sizing.value).toBe("fixed");
    expect(sizing.disabled).toBe(true);

    requiredForm(root, "#strategy-composer-form").dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
    await flushPromises();

    expect(gateway.plans).toHaveLength(1);
    expect(gateway.plans[0]?.span_id).toBe(REVIEW_ID);
    expect(root.textContent).toContain("Planned order span");
    expect(root.textContent).toContain("20000000-0…00000001");
    const submit = requiredButton(
      root,
      '[data-composer-action="submit"]',
    );
    expect(submit.disabled).toBe(false);

    submit.click();
    await flushPromises();
    expect(gateway.spans).toHaveLength(1);
    expect(gateway.spans[0]).toStrictEqual(gateway.plans[0]);
    expect(root.textContent).toContain("Submission confirmed");
  });

  it("renders outcome-unknown without any retry action", async () => {
    const gateway = new ViewGateway();
    gateway.singleError = new OperatorOutcomeUnknownError(
      "v1.stealth.create",
      "socket closed",
    );
    const { root } = mount(gateway);
    updateControl(root, "totalSize", "0.01");
    updateControl(root, "singleLimitPrice", "90000");
    updateControl(root, "priceThreshold", "89500");

    requiredForm(root, "#strategy-composer-form").dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
    await flushPromises();
    requiredButton(root, '[data-composer-action="submit"]').click();
    await flushPromises();

    expect(gateway.singles).toHaveLength(1);
    expect(root.textContent).toContain("Outcome unknown");
    expect(root.textContent).toContain("Do not retry from this screen");
    expect(root.querySelector('[data-composer-action="submit"]')).toBeNull();
    expect(root.querySelector('[data-composer-action="resume"]')).toBeNull();
  });
});
