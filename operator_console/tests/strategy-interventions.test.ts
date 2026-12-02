import { describe, expect, it } from "vitest";

import type {
  StealthCancelResult,
  StealthMoveRevealedResult,
  StealthRehideResult,
  StealthRepriceNowResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
} from "../src/protocol/session";
import {
  buildInterventionAvailability,
  StrategyInterventionController,
  type StrategyInterventionContext,
  type StrategyInterventionGateway,
} from "../src/strategy-interventions";
import { makeChildOrder, makeRootOrder } from "./fixtures";

class Gateway implements StrategyInterventionGateway {
  public readonly cancelCalls: ParamsFor<"v1.stealth.cancel">[] = [];
  public readonly rehideCalls: ParamsFor<"v1.stealth.rehide">[] = [];
  public readonly repriceCalls: ParamsFor<"v1.stealth.reprice_now">[] = [];
  public readonly moveCalls: ParamsFor<"v1.stealth.move_revealed">[] = [];
  public cancelErrors: Error[] = [];
  public moveError: Error | null = null;

  public cancelStealthOrder(
    params: ParamsFor<"v1.stealth.cancel">,
  ): Promise<StealthCancelResult> {
    this.cancelCalls.push(params);
    const error = this.cancelErrors.shift();
    if (error !== undefined) {
      return Promise.reject(error);
    }
    return Promise.resolve({
      outcome: "accepted_pending",
      client_order_id: params.client_order_id,
      accepted: true,
      exchange_cancel_pending: true,
      order: null,
      message: "Withdrawal confirmation is pending.",
    });
  }

  public rehideStealthOrder(
    params: ParamsFor<"v1.stealth.rehide">,
  ): Promise<StealthRehideResult> {
    this.rehideCalls.push(params);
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
    this.repriceCalls.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      client_order_id: params.client_order_id,
      processed: 0,
    });
  }

  public moveRevealedStealthOrder(
    params: ParamsFor<"v1.stealth.move_revealed">,
  ): Promise<StealthMoveRevealedResult> {
    this.moveCalls.push(params);
    if (this.moveError !== null) {
      return Promise.reject(this.moveError);
    }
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

function readyContext(
  overrides: Partial<StrategyInterventionContext> = {},
): StrategyInterventionContext {
  return {
    connectionReady: true,
    engineState: "RUNNING",
    isAdmitting: true,
    selectedOrder: makeChildOrder({
      limit_price: 90_000,
      executed_size: 0,
      anchor_repricing_policy_json: { enabled: true },
      anchor_repricing_state_json: {
        active_placement_client_order_id: "placement-active",
        active_exchange_order_id: "exchange-active",
      },
    }),
    ...overrides,
  };
}

describe("strategy intervention eligibility", () => {
  it("keeps wind-down cancellation available while paused but closes originating actions", () => {
    const context = readyContext({
      engineState: "PAUSED",
      isAdmitting: false,
    });
    const availability = buildInterventionAvailability(context);

    expect(availability.cancel.enabled).toBe(true);
    expect(availability.rehide).toMatchObject({
      enabled: false,
      reason: "This intervention requires RUNNING admission.",
    });
    expect(availability.move.enabled).toBe(false);
    expect(availability.reprice.enabled).toBe(false);
  });

  it("blocks conflicting rearm actions and a repeat operator cancellation", () => {
    const pendingRehide = buildInterventionAvailability(
      readyContext({
        selectedOrder: makeChildOrder({
          limit_price: 90_000,
          executed_size: 0,
          anchor_repricing_policy_json: { enabled: true },
          anchor_repricing_state_json: {
            pending_rearm: { return_to_hidden: true },
          },
        }),
      }),
    );
    expect(pendingRehide.cancel.enabled).toBe(true);
    expect(pendingRehide.rehide.enabled).toBe(false);
    expect(pendingRehide.move.enabled).toBe(false);
    expect(pendingRehide.reprice.enabled).toBe(false);

    const pendingCancel = buildInterventionAvailability(
      readyContext({
        selectedOrder: makeRootOrder({
          executed_size: 0,
          anchor_repricing_state_json: {
            operator_cancel_requested_at: "2026-12-01T12:00:00Z",
          },
        }),
      }),
    );
    expect(pendingCancel.cancel.enabled).toBe(false);
  });

  it("allows cancellation for ambiguous terminal exposure but not a proven close", () => {
    const ambiguous = makeRootOrder({
      status: "CANCELLED",
      revealed_size: 1,
      executed_size: 0,
      anchor_repricing_state_json: {},
      revealed_orders: [{ placement_success: true }],
    });
    const closed = makeRootOrder({
      status: "CANCELLED",
      revealed_size: 1,
      executed_size: 0,
      anchor_repricing_state_json: {
        active_placement_client_order_id: null,
        active_exchange_order_id: null,
      },
      revealed_orders: [{ placement_success: true }],
    });

    expect(
      buildInterventionAvailability(
        readyContext({ selectedOrder: ambiguous }),
      ).cancel.enabled,
    ).toBe(true);
    expect(
      buildInterventionAvailability(readyContext({ selectedOrder: closed }))
        .cancel.enabled,
    ).toBe(false);
  });
});

describe("strategy intervention controller", () => {
  it("freezes a reviewed cancellation and reports accepted-pending without optimistic state", async () => {
    const gateway = new Gateway();
    const controller = new StrategyInterventionController(gateway);
    controller.updateContext(readyContext());

    controller.review("cancel");
    const review = controller.getState().review;
    expect(review?.kind).toBe("cancel");
    expect(Object.isFrozen(review)).toBe(true);
    expect(Object.isFrozen(review?.request)).toBe(true);
    expect(gateway.cancelCalls).toHaveLength(0);

    await controller.submitReviewed();

    expect(gateway.cancelCalls).toEqual([
      { client_order_id: "strategy-child" },
    ]);
    expect(controller.getState().outcome).toMatchObject({
      kind: "accepted_pending",
      retryExactReview: false,
    });
    expect(controller.getState().context.selectedOrder?.status).toBe(
      "REVEALED",
    );
  });

  it("invalidates an unsubmitted review when authoritative evidence changes", () => {
    const controller = new StrategyInterventionController(new Gateway());
    controller.updateContext(readyContext());
    controller.review("rehide");

    controller.updateContext(
      readyContext({
        selectedOrder: makeChildOrder({
          limit_price: 90_000,
          executed_size: 0.001,
          anchor_repricing_policy_json: { enabled: true },
          anchor_repricing_state_json: {
            active_placement_client_order_id: "placement-active",
            active_exchange_order_id: "exchange-active",
          },
        }),
      }),
    );

    expect(controller.getState()).toMatchObject({
      phase: "idle",
      review: null,
      validationError:
        "Authoritative order evidence changed before submission. Review the action again.",
    });
  });

  it("submits the exact reviewed move payload", async () => {
    const gateway = new Gateway();
    const controller = new StrategyInterventionController(gateway);
    controller.updateContext(readyContext());
    controller.updateMoveDraft("newLimitPrice", "89950.25");
    controller.updateMoveDraft("reason", "operator_reprice");
    controller.updateMoveDraft("notes", "Reduce distance to market");
    controller.review("move");

    const request = controller.getState().review?.request;
    expect(request).toEqual({
      client_order_id: "strategy-child",
      new_limit_price: 89_950.25,
      reason: "operator_reprice",
      notes: "Reduce distance to market",
    });
    expect(Object.isFrozen(request)).toBe(true);

    await controller.submitReviewed();

    expect(gateway.moveCalls).toHaveLength(1);
    expect(gateway.moveCalls[0]).toBe(request);
    expect(controller.getState().outcome).toMatchObject({
      kind: "succeeded",
      title: "Revealed placement moved",
    });
  });

  it("allows only an exact reviewed retry when the request was not sent", async () => {
    const gateway = new Gateway();
    gateway.cancelErrors.push(
      new OperatorRequestNotSentError(
        "v1.stealth.cancel",
        "socket closed before send",
      ),
    );
    const controller = new StrategyInterventionController(gateway);
    controller.updateContext(readyContext());
    controller.review("cancel");
    const reviewedRequest = controller.getState().review?.request;

    await controller.submitReviewed();
    expect(controller.getState()).toMatchObject({
      phase: "reviewing",
      outcome: { kind: "not_sent", retryExactReview: true },
    });

    await controller.submitReviewed();
    expect(gateway.cancelCalls).toHaveLength(2);
    expect(gateway.cancelCalls[0]).toBe(reviewedRequest);
    expect(gateway.cancelCalls[1]).toBe(reviewedRequest);
    expect(controller.getState().phase).toBe("outcome");
  });

  it("does not offer or perform a retry after an unknown move outcome", async () => {
    const gateway = new Gateway();
    gateway.moveError = new OperatorOutcomeUnknownError(
      "v1.stealth.move_revealed",
      "transport lost",
    );
    const controller = new StrategyInterventionController(gateway);
    controller.updateContext(readyContext());
    controller.updateMoveDraft("newLimitPrice", "89900");
    controller.review("move");

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.moveCalls).toHaveLength(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "unknown", retryExactReview: false },
    });
  });
});
