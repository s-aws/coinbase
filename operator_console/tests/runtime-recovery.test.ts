import { describe, expect, it } from "vitest";

import type {
  RuntimeControlResult,
  RuntimeStatus,
  StealthLifecycleRequeueResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
} from "../src/protocol/session";
import {
  buildRuntimeRecoveryAvailability,
  RuntimeRecoveryController,
  type RuntimeRecoveryContext,
  type RuntimeRecoveryGateway,
} from "../src/runtime-recovery";
import { makeLifecycleHealth, makeRuntime } from "./fixtures";

const EVENT_ID = "40000000-0000-4000-8000-000000000001";
const CLIENT_ORDER_ID = "20000000-0000-4000-8000-000000000001";

class Gateway implements RuntimeRecoveryGateway {
  public resumeCalls = 0;
  public readonly requeueCalls: ParamsFor<"v1.audit.stealth_lifecycle.requeue">[] = [];
  public resumeErrors: Error[] = [];
  public requeueError: Error | null = null;
  public requeueClientOrderId = CLIENT_ORDER_ID;

  public resumeRuntime(): Promise<RuntimeControlResult> {
    this.resumeCalls += 1;
    const error = this.resumeErrors.shift();
    if (error !== undefined) {
      return Promise.reject(error);
    }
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
    if (this.requeueError !== null) {
      return Promise.reject(this.requeueError);
    }
    return Promise.resolve({
      outcome: "succeeded",
      event_id: params.event_id,
      client_order_id: this.requeueClientOrderId,
      delivery_status: "RETRY",
      changed: true,
    });
  }
}

function readyContext(
  overrides: Partial<RuntimeRecoveryContext> = {},
): RuntimeRecoveryContext {
  const lifecycle = makeLifecycleHealth();
  return {
    connectionReady: true,
    runtime: {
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
            attempt_count: 3,
            last_error: "projection failed",
            quarantined_at: "2026-12-01T10:05:00Z",
          },
        ],
      },
    },
    ...overrides,
  };
}

function requireRuntime(context: RuntimeRecoveryContext): RuntimeStatus {
  if (context.runtime === null) {
    throw new Error("Expected a runtime fixture");
  }
  return context.runtime;
}

describe("runtime recovery eligibility", () => {
  it("keeps Resume and lifecycle requeue on independent gates", () => {
    const paused = buildRuntimeRecoveryAvailability(readyContext());
    expect(paused.resume.enabled).toBe(true);
    expect(paused.requeue.enabled).toBe(true);

    const pausedContext = readyContext();
    const running = buildRuntimeRecoveryAvailability(
      readyContext({
        runtime: {
          ...requireRuntime(pausedContext),
          engine_state: "RUNNING",
          is_admitting: true,
        },
      }),
    );
    expect(running.resume).toMatchObject({ enabled: false });
    expect(running.requeue.enabled).toBe(true);
  });
});

describe("runtime recovery controller", () => {
  it("freezes and submits the exact reviewed Resume boundary", async () => {
    const gateway = new Gateway();
    const controller = new RuntimeRecoveryController(gateway);
    controller.updateContext(readyContext());

    controller.reviewResume();
    const review = controller.getState().review;
    expect(review).toMatchObject({
      kind: "resume",
      snapshot: {
        engineState: "PAUSED",
        isAdmitting: false,
        totalInflight: 0,
        lifecycleQuarantines: 1,
      },
    });
    expect(Object.isFrozen(review)).toBe(true);
    expect(gateway.resumeCalls).toBe(0);

    await controller.submitReviewed();

    expect(gateway.resumeCalls).toBe(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "succeeded", retryExactReview: false },
    });
    expect(controller.getState().context.runtime?.engine_state).toBe("PAUSED");
  });

  it("ignores timestamp churn but invalidates changed Resume evidence", () => {
    const controller = new RuntimeRecoveryController(new Gateway());
    const context = readyContext();
    const runtime = requireRuntime(context);
    controller.updateContext(context);
    controller.reviewResume();

    controller.updateContext({
      ...context,
      runtime: {
        ...runtime,
        timestamp: "2026-12-01T10:10:00Z",
        lifecycle_delivery: {
          ...runtime.lifecycle_delivery,
          captured_at: "2026-12-01T10:10:00Z",
          last_success_at: "2026-12-01T10:09:59Z",
        },
      },
    });
    expect(controller.getState().phase).toBe("reviewing");

    controller.updateContext({
      ...context,
      runtime: {
        ...runtime,
        inflight: { placements: 1 },
        total_inflight: 1,
      },
    });
    expect(controller.getState()).toMatchObject({
      phase: "idle",
      review: null,
      validationError:
        "Authoritative recovery evidence changed before submission. Review the action again.",
    });
  });

  it("binds lifecycle recovery to one event and logical client identity", async () => {
    const gateway = new Gateway();
    const controller = new RuntimeRecoveryController(gateway);
    controller.updateContext(readyContext());

    controller.reviewRequeue(EVENT_ID);
    const review = controller.getState().review;
    expect(review).toMatchObject({
      kind: "requeue",
      request: { event_id: EVENT_ID },
      target: {
        eventId: EVENT_ID,
        clientOrderId: CLIENT_ORDER_ID,
        attemptCount: 3,
      },
    });
    await controller.submitReviewed();

    expect(gateway.requeueCalls).toEqual([{ event_id: EVENT_ID }]);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: {
        kind: "succeeded",
        title: "Lifecycle event requeued",
      },
    });
    expect(
      controller.getState().context.runtime?.lifecycle_delivery.quarantines,
    ).toHaveLength(1);
  });

  it("treats mismatched requeue ownership as unknown and never retries", async () => {
    const gateway = new Gateway();
    gateway.requeueClientOrderId =
      "20000000-0000-4000-8000-000000000009";
    const controller = new RuntimeRecoveryController(gateway);
    controller.updateContext(readyContext());
    controller.reviewRequeue(EVENT_ID);

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.requeueCalls).toHaveLength(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "unknown", retryExactReview: false },
    });
  });

  it("allows only the frozen review after a proven pre-send failure", async () => {
    const gateway = new Gateway();
    gateway.resumeErrors.push(
      new OperatorRequestNotSentError(
        "v1.runtime.resume",
        "socket closed before send",
      ),
    );
    const controller = new RuntimeRecoveryController(gateway);
    controller.updateContext(readyContext());
    controller.reviewResume();
    const review = controller.getState().review;

    await controller.submitReviewed();
    expect(controller.getState()).toMatchObject({
      phase: "reviewing",
      outcome: { kind: "not_sent", retryExactReview: true },
    });
    expect(controller.getState().review).toBe(review);

    await controller.submitReviewed();
    expect(gateway.resumeCalls).toBe(2);
    expect(controller.getState().outcome?.kind).toBe("succeeded");
  });

  it("never replays a sent command with an unknown outcome", async () => {
    const gateway = new Gateway();
    gateway.requeueError = new OperatorOutcomeUnknownError(
      "v1.audit.stealth_lifecycle.requeue",
      "transport lost",
    );
    const controller = new RuntimeRecoveryController(gateway);
    controller.updateContext(readyContext());
    controller.reviewRequeue(EVENT_ID);

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.requeueCalls).toHaveLength(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "unknown", retryExactReview: false },
    });
  });
});
