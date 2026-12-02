import { describe, expect, it } from "vitest";

import type {
  RuntimeStatus,
  StealthClearAllResult,
} from "../src/protocol/generated/operator-api";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "../src/protocol/session";
import {
  buildStrategyCleanupAvailability,
  CLEAR_ALL_CONFIRMATION,
  StrategyCleanupController,
  type StrategyCleanupContext,
  type StrategyCleanupGateway,
} from "../src/strategy-cleanup";
import {
  makeChildOrder,
  makeRootOrder,
  makeRuntime,
  makeStealthProjection,
} from "./fixtures";

const ROOT_ID = "10000000-0000-4000-8000-000000000001";
const CHILD_ID = "20000000-0000-4000-8000-000000000001";

class Gateway implements StrategyCleanupGateway {
  public calls = 0;
  public errors: Error[] = [];

  public clearStealthOrders(): Promise<StealthClearAllResult> {
    this.calls += 1;
    const error = this.errors.shift();
    if (error !== undefined) {
      return Promise.reject(error);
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

function readyContext(
  overrides: Partial<StrategyCleanupContext> = {},
): StrategyCleanupContext {
  return {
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
          operator_cancel_requested_at: "2026-12-01T10:05:00Z",
        },
      }),
      makeRootOrder({
        client_order_id: ROOT_ID,
        parent_client_order_id: null,
      }),
    ]),
    ...overrides,
  };
}

function requireRuntime(context: StrategyCleanupContext): RuntimeStatus {
  if (context.runtime === null) {
    throw new Error("Expected runtime fixture");
  }
  return context.runtime;
}

describe("strategy cleanup eligibility", () => {
  it("allows server-supported wind-down states and rejects missing or stopped evidence", () => {
    expect(buildStrategyCleanupAvailability(readyContext()).enabled).toBe(true);
    const drainingContext = readyContext();
    expect(
      buildStrategyCleanupAvailability({
        ...drainingContext,
        runtime: {
          ...requireRuntime(drainingContext),
          engine_state: "DRAINING",
          is_stopping: true,
        },
      }).enabled,
    ).toBe(true);

    const stoppedContext = readyContext();
    expect(
      buildStrategyCleanupAvailability({
        ...stoppedContext,
        runtime: {
          ...requireRuntime(stoppedContext),
          engine_state: "STOPPED",
          is_stopping: true,
        },
      }),
    ).toMatchObject({ enabled: false });
    expect(
      buildStrategyCleanupAvailability({
        ...readyContext(),
        connectionReady: false,
      }).enabled,
    ).toBe(false);
    expect(
      buildStrategyCleanupAvailability({ ...readyContext(), stealth: null })
        .enabled,
    ).toBe(false);
  });
});

describe("strategy cleanup controller", () => {
  it("freezes every sorted logical identity and requires exact confirmation", async () => {
    const gateway = new Gateway();
    const controller = new StrategyCleanupController(gateway);
    controller.updateContext(readyContext());

    controller.reviewClearAll();
    const review = controller.getState().review;
    expect(review?.orders.map((order) => order.clientOrderId)).toEqual([
      ROOT_ID,
      CHILD_ID,
    ]);
    expect(review).toMatchObject({
      rootCount: 1,
      childCount: 1,
      nonterminalCount: 2,
      unresolvedExposureCount: 1,
    });
    expect(review?.orders[1]).toMatchObject({
      activePlacementClientOrderId: "placement-client-1",
      activeExchangeOrderId: "exchange-order-1",
      operatorCancelRequestedAt: "2026-12-01T10:05:00Z",
      unresolvedExposure: true,
    });
    expect(Object.isFrozen(review)).toBe(true);
    expect(Object.isFrozen(review?.orders)).toBe(true);

    await controller.submitReviewed();
    expect(gateway.calls).toBe(0);
    expect(controller.getState().validationError).toContain("Type CLEAR ALL");

    controller.updateConfirmation(CLEAR_ALL_CONFIRMATION);
    await controller.submitReviewed();
    expect(gateway.calls).toBe(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "succeeded", retryExactReview: false },
    });
    expect(controller.getState().context.stealth?.orders).toHaveProperty(
      ROOT_ID,
    );
  });

  it("does not count a proven external cancellation as unresolved exposure", () => {
    const controller = new StrategyCleanupController(new Gateway());
    controller.updateContext(
      readyContext({
        stealth: makeStealthProjection([
          makeRootOrder({
            client_order_id: ROOT_ID,
            status: "CANCELLED",
            revealed_size: 1,
            executed_size: 0,
            anchor_repricing_state_json: {
              active_placement_client_order_id: null,
              active_exchange_order_id: null,
            },
            revealed_orders: [{ placement_success: true }],
          }),
        ]),
      }),
    );

    controller.reviewClearAll();

    expect(controller.getState().review).toMatchObject({
      unresolvedExposureCount: 0,
      orders: [{ unresolvedExposure: false }],
    });
  });

  it("ignores capture timestamp churn but invalidates material order and lifecycle changes", () => {
    const controller = new StrategyCleanupController(new Gateway());
    const context = readyContext();
    const runtime = requireRuntime(context);
    const stealth = context.stealth;
    if (stealth === null) {
      throw new Error("Expected stealth fixture");
    }
    controller.updateContext(context);
    controller.reviewClearAll();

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
      stealth: {
        ...stealth,
        timestamp: "2026-12-01T10:10:00Z",
      },
    });
    expect(controller.getState().phase).toBe("reviewing");

    controller.updateContext({
      ...context,
      stealth: makeStealthProjection([
        makeRootOrder({
          client_order_id: ROOT_ID,
          parent_client_order_id: null,
          remaining_size: 0.75,
        }),
      ]),
    });
    expect(controller.getState()).toMatchObject({
      phase: "idle",
      review: null,
      validationError:
        "Authoritative cleanup evidence changed before submission. Review Clear All again.",
    });

    controller.updateContext(context);
    controller.reviewClearAll();
    controller.updateContext({
      ...context,
      runtime: {
        ...runtime,
        lifecycle_delivery: {
          ...runtime.lifecycle_delivery,
          total_undelivered: 1,
          oldest_undelivered_at: "2026-12-01T10:11:00Z",
          status_counts: {
            ...runtime.lifecycle_delivery.status_counts,
            PENDING: 1,
          },
        },
      },
    });
    expect(controller.getState().phase).toBe("idle");
  });

  it("preserves the exact review only after a proven pre-send failure", async () => {
    const gateway = new Gateway();
    gateway.errors.push(
      new OperatorRequestNotSentError(
        "v1.stealth.clear_all",
        "socket closed before send",
      ),
    );
    const controller = new StrategyCleanupController(gateway);
    controller.updateContext(readyContext());
    controller.reviewClearAll();
    controller.updateConfirmation(CLEAR_ALL_CONFIRMATION);
    const review = controller.getState().review;

    await controller.submitReviewed();
    expect(controller.getState()).toMatchObject({
      phase: "reviewing",
      outcome: { kind: "not_sent", retryExactReview: true },
    });
    expect(controller.getState().review).toBe(review);

    await controller.submitReviewed();
    expect(gateway.calls).toBe(2);
    expect(controller.getState().outcome?.kind).toBe("succeeded");
  });

  it("never replays an unknown sent outcome", async () => {
    const gateway = new Gateway();
    gateway.errors.push(
      new OperatorOutcomeUnknownError(
        "v1.stealth.clear_all",
        "transport lost",
      ),
    );
    const controller = new StrategyCleanupController(gateway);
    controller.updateContext(readyContext());
    controller.reviewClearAll();
    controller.updateConfirmation(CLEAR_ALL_CONFIRMATION);

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.calls).toBe(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "unknown", retryExactReview: false },
    });
  });

  it("surfaces guarded server blockage with cancellation evidence and no retry", async () => {
    const gateway = new Gateway();
    gateway.errors.push(
      new OperatorRpcError({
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
      }),
    );
    const controller = new StrategyCleanupController(gateway);
    controller.updateContext(readyContext());
    controller.reviewClearAll();
    controller.updateConfirmation(CLEAR_ALL_CONFIRMATION);

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.calls).toBe(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: {
        kind: "blocked",
        title: "Clear All blocked; no rows deleted",
        retryExactReview: false,
      },
    });
    expect(controller.getState().outcome?.evidence).toContainEqual({
      label: "Rows deleted",
      value: "0",
    });
    expect(controller.getState().outcome?.evidence).toContainEqual({
      label: "Exchange cancellation pending",
      value: "Yes",
    });
  });
});
