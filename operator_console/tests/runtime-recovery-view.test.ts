// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  RuntimeControlResult,
  RuntimeStatus,
  StealthLifecycleRequeueResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  RuntimeRecoveryController,
  type RuntimeRecoveryGateway,
} from "../src/runtime-recovery";
import { RuntimeRecoveryView } from "../src/runtime-recovery-view";
import { makeLifecycleHealth, makeRuntime } from "./fixtures";

const EVENT_ID = "40000000-0000-4000-8000-000000000001";
const CLIENT_ORDER_ID = "20000000-0000-4000-8000-000000000001";

class ViewGateway implements RuntimeRecoveryGateway {
  public resumeCalls = 0;
  public readonly requeueCalls: ParamsFor<"v1.audit.stealth_lifecycle.requeue">[] = [];

  public resumeRuntime(): Promise<RuntimeControlResult> {
    this.resumeCalls += 1;
    return Promise.resolve({
      outcome: "succeeded",
      changed: true,
      engine_state: "RUNNING",
      startup_pause_pending: false,
    });
  }

  public requeueStealthLifecycleEvent(
    params: ParamsFor<"v1.audit.stealth_lifecycle.requeue">,
  ): Promise<StealthLifecycleRequeueResult> {
    this.requeueCalls.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      event_id: params.event_id,
      client_order_id: CLIENT_ORDER_ID,
      delivery_status: "RETRY",
      changed: true,
    });
  }
}

function pausedRuntime(): RuntimeStatus {
  const lifecycle = makeLifecycleHealth();
  return {
    ...makeRuntime(),
    engine_state: "PAUSED",
    is_admitting: false,
    inflight: {},
    total_inflight: 0,
    lifecycle_delivery: {
      ...lifecycle,
      status_counts: {
        ...lifecycle.status_counts,
        QUARANTINED: 1,
      },
      total_undelivered: 1,
      quarantines: [
        {
          event_id: EVENT_ID,
          client_order_id: CLIENT_ORDER_ID,
          attempt_count: 4,
          last_error: "durable projection failed",
          quarantined_at: "2026-12-01T10:05:00Z",
        },
      ],
    },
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

function mount(gateway: ViewGateway) {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new RuntimeRecoveryController(gateway);
  const view = new RuntimeRecoveryView(root, {
    onReviewResume: () => {
      controller.reviewResume();
    },
    onReviewRequeue: (eventId) => {
      controller.reviewRequeue(eventId);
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

describe("runtime recovery view", () => {
  it("requires immutable review before Resume and shows the global warning", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    requiredButton(root, "#recovery-review-resume").click();

    expect(gateway.resumeCalls).toBe(0);
    expect(requiredElement(root, "#recovery-review").hidden).toBe(false);
    expect(requiredElement(root, "#recovery-review-title").textContent).toBe(
      "Open global execution admission",
    );
    expect(
      requiredElement(root, "#recovery-review-warning").textContent,
    ).toContain("global execution admission");

    requiredButton(root, "#recovery-review-submit").click();
    await flushPromises();

    expect(gateway.resumeCalls).toBe(1);
    expect(requiredElement(root, "#recovery-outcome-title").textContent).toBe(
      "Runtime resumed",
    );
  });

  it("renders durable quarantine evidence and submits the selected event only", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    expect(root.textContent).toContain(EVENT_ID);
    expect(root.textContent).toContain(CLIENT_ORDER_ID);
    expect(root.textContent).toContain("durable projection failed");
    requiredButton(root, `[data-recovery-requeue="${EVENT_ID}"]`).click();

    expect(gateway.requeueCalls).toHaveLength(0);
    expect(requiredElement(root, "#recovery-review-evidence").textContent).toContain(
      EVENT_ID,
    );
    expect(requiredElement(root, "#recovery-review-evidence").textContent).toContain(
      CLIENT_ORDER_ID,
    );
    expect(
      requiredElement(root, "#recovery-review-warning").textContent,
    ).toContain("does not reopen trading admission");

    requiredButton(root, "#recovery-review-submit").click();
    await flushPromises();

    expect(gateway.requeueCalls).toEqual([{ event_id: EVENT_ID }]);
    expect(requiredElement(root, "#recovery-outcome-title").textContent).toBe(
      "Lifecycle event requeued",
    );
  });

  it("disables Resume while RUNNING without hiding exact requeue", () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    controller.updateContext({
      connectionReady: true,
      runtime: {
        ...pausedRuntime(),
        engine_state: "RUNNING",
        is_admitting: true,
      },
    });

    expect(requiredButton(root, "#recovery-review-resume").disabled).toBe(true);
    expect(
      requiredButton(root, `[data-recovery-requeue="${EVENT_ID}"]`).disabled,
    ).toBe(false);
  });
});
