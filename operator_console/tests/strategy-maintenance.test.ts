import { describe, expect, it } from "vitest";

import type {
  StealthUpdatePriceConditionResult,
  StrategyUpdateReplacementLimitResult,
  StrategyUpdateTargetResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
} from "../src/protocol/session";
import {
  buildStrategyMaintenanceAvailability,
  StrategyMaintenanceController,
  type StrategyMaintenanceContext,
  type StrategyMaintenanceGateway,
} from "../src/strategy-maintenance";
import { makeChildOrder, makeRootOrder } from "./fixtures";

class Gateway implements StrategyMaintenanceGateway {
  public readonly targetCalls: ParamsFor<"v1.strategy.update_target">[] = [];
  public readonly replacementCalls: ParamsFor<"v1.strategy.update_replacement_limit">[] = [];
  public readonly priceCalls: ParamsFor<"v1.stealth.update_price_condition">[] = [];
  public targetErrors: Error[] = [];
  public priceError: Error | null = null;

  public updateStrategyTarget(
    params: ParamsFor<"v1.strategy.update_target">,
  ): Promise<StrategyUpdateTargetResult> {
    this.targetCalls.push(params);
    const error = this.targetErrors.shift();
    if (error !== undefined) {
      return Promise.reject(error);
    }
    return Promise.resolve({
      outcome: "succeeded",
      ...params,
    });
  }

  public updateStrategyReplacementLimit(
    params: ParamsFor<"v1.strategy.update_replacement_limit">,
  ): Promise<StrategyUpdateReplacementLimitResult> {
    this.replacementCalls.push(params);
    return Promise.resolve({
      outcome: "succeeded",
      ...params,
    });
  }

  public updateStealthPriceCondition(
    params: ParamsFor<"v1.stealth.update_price_condition">,
  ): Promise<StealthUpdatePriceConditionResult> {
    this.priceCalls.push(params);
    if (this.priceError !== null) {
      return Promise.reject(this.priceError);
    }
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

function readyContext(
  overrides: Partial<StrategyMaintenanceContext> = {},
): StrategyMaintenanceContext {
  return {
    connectionReady: true,
    engineState: "RUNNING",
    rootOrder: makeRootOrder({
      target_movement: 1.5,
      target_movement_type: "P",
      max_order_replacements: 3,
      reveal_condition_type: "PRICE",
      reveal_condition_json: {
        type: "price",
        price_threshold: 90_000,
        hold_duration_seconds: 2,
      },
    }),
    ...overrides,
  };
}

describe("strategy maintenance eligibility", () => {
  it("permits root-owned edits while paused but never targets a child", () => {
    const paused = buildStrategyMaintenanceAvailability(
      readyContext({ engineState: "PAUSED" }),
    );
    expect(paused.target.enabled).toBe(true);
    expect(paused.replacement.enabled).toBe(true);
    expect(paused.price.enabled).toBe(true);

    const child = buildStrategyMaintenanceAvailability(
      readyContext({ rootOrder: makeChildOrder() }),
    );
    expect(child.target).toMatchObject({
      enabled: false,
      reason:
        "Strategy maintenance must target the original root client_order_id.",
    });
  });
});

describe("strategy maintenance controller", () => {
  it("does not reinterpret blank numeric drafts as zero", () => {
    const controller = new StrategyMaintenanceController(new Gateway());
    controller.updateContext(
      readyContext({
        rootOrder: makeRootOrder({
          target_movement: null,
          max_order_replacements: null,
          reveal_condition_type: "PRICE",
          reveal_condition_json: { type: "price", price_threshold: 90_000 },
        }),
      }),
    );

    controller.review("target");
    expect(controller.getState().validationError).toContain(
      "finite non-negative number",
    );
    controller.review("replacement");
    expect(controller.getState().validationError).toContain(
      "non-negative whole number",
    );
  });

  it("freezes and submits the exact reviewed future target", async () => {
    const gateway = new Gateway();
    const controller = new StrategyMaintenanceController(gateway);
    controller.updateContext(readyContext());
    controller.updateDraft("targetMovement", "2.25");
    controller.updateDraft("targetMovementType", "A");

    controller.review("target");
    const review = controller.getState().review;
    expect(review).toMatchObject({
      kind: "target",
      request: {
        parent_client_order_id: "strategy-root",
        target_movement: 2.25,
        target_movement_type: "A",
      },
    });
    expect(Object.isFrozen(review)).toBe(true);
    expect(Object.isFrozen(review?.request)).toBe(true);
    expect(gateway.targetCalls).toHaveLength(0);

    await controller.submitReviewed();

    expect(gateway.targetCalls).toHaveLength(1);
    expect(gateway.targetCalls[0]).toBe(review?.request);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "succeeded", retryExactReview: false },
    });
    expect(controller.getState().context.rootOrder?.target_movement).toBe(1.5);
  });

  it("submits replacement and price-condition edits as separate commands", async () => {
    const gateway = new Gateway();
    const controller = new StrategyMaintenanceController(gateway);
    controller.updateContext(readyContext());
    controller.updateDraft("replacementLimit", "7");
    controller.review("replacement");
    await controller.submitReviewed();

    expect(gateway.replacementCalls).toEqual([
      {
        parent_client_order_id: "strategy-root",
        max_order_replacements: 7,
      },
    ]);

    controller.dismissOutcome();
    controller.updateDraft("priceThreshold", "90500.5");
    controller.updateDraft("holdDurationSeconds", "5");
    controller.review("price");
    await controller.submitReviewed();

    expect(gateway.priceCalls).toEqual([
      {
        client_order_id: "strategy-root",
        price_threshold: 90_500.5,
        hold_duration_seconds: 5,
      },
    ]);
  });

  it("invalidates review and refreshes idle drafts when root evidence changes", () => {
    const controller = new StrategyMaintenanceController(new Gateway());
    controller.updateContext(readyContext());
    controller.review("replacement");

    controller.updateContext(
      readyContext({
        rootOrder: makeRootOrder({
          target_movement: 3,
          target_movement_type: "P",
          max_order_replacements: 9,
          reveal_condition_type: "PRICE",
          reveal_condition_json: {
            type: "price",
            price_threshold: 91_000,
          },
          updated_at: "2026-12-01T10:02:00Z",
        }),
      }),
    );

    expect(controller.getState()).toMatchObject({
      phase: "idle",
      review: null,
      draft: {
        targetMovement: "3",
        replacementLimit: "9",
        priceThreshold: "91000",
      },
      validationError:
        "Authoritative root strategy evidence changed before submission. Review the edit again.",
    });
  });

  it("allows only the same reviewed retry after a proven not-sent request", async () => {
    const gateway = new Gateway();
    gateway.targetErrors.push(
      new OperatorRequestNotSentError(
        "v1.strategy.update_target",
        "socket closed before send",
      ),
    );
    const controller = new StrategyMaintenanceController(gateway);
    controller.updateContext(readyContext());
    controller.review("target");
    const request = controller.getState().review?.request;

    await controller.submitReviewed();
    expect(controller.getState()).toMatchObject({
      phase: "reviewing",
      outcome: { kind: "not_sent", retryExactReview: true },
    });

    await controller.submitReviewed();
    expect(gateway.targetCalls).toHaveLength(2);
    expect(gateway.targetCalls[0]).toBe(request);
    expect(gateway.targetCalls[1]).toBe(request);
  });

  it("never retries an unknown price-condition outcome", async () => {
    const gateway = new Gateway();
    gateway.priceError = new OperatorOutcomeUnknownError(
      "v1.stealth.update_price_condition",
      "transport lost",
    );
    const controller = new StrategyMaintenanceController(gateway);
    controller.updateContext(readyContext());
    controller.review("price");

    await controller.submitReviewed();
    await controller.submitReviewed();

    expect(gateway.priceCalls).toHaveLength(1);
    expect(controller.getState()).toMatchObject({
      phase: "outcome",
      outcome: { kind: "unknown", retryExactReview: false },
    });
  });
});
