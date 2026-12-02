import { describe, expect, it } from "vitest";

import type {
  CreateOrderParams,
  CreateSpanParams,
  StealthCreateResult,
  StealthCreateSpanResult,
  StealthPlanSpanResult,
  StealthSpanPlannedOrder,
} from "../src/protocol/generated/operator-api";
import {
  OperatorOutcomeUnknownError,
  OperatorRpcError,
} from "../src/protocol/session";
import {
  buildSingleComposerRequest,
  createDefaultComposerDraft,
  StrategyComposerController,
  type StrategyComposerGateway,
} from "../src/strategy-composer";

const IDS = [
  "10000000-0000-4000-8000-000000000001",
  "10000000-0000-4000-8000-000000000002",
];

function sequentialIds(): () => string {
  let index = 0;
  return () => IDS[index++] ?? "10000000-0000-4000-8000-999999999999";
}

function planResult(params: CreateSpanParams): StealthPlanSpanResult {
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
    anchor_repricing_policy: params.anchor_repricing_policy ?? {
      enabled: false,
    },
  })) as [StealthSpanPlannedOrder, ...StealthSpanPlannedOrder[]];
  return {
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
  };
}

function spanResult(
  params: CreateSpanParams,
  outcome: "succeeded" | "partial",
): StealthCreateSpanResult {
  const partial = outcome === "partial";
  return {
    outcome,
    span: {
      span_id: params.span_id,
      status: partial ? "partial" : "success",
      creation_mode: params.creation_mode,
      size_distribution: params.size_distribution,
      requested_count: params.order_count,
      requested_total_size: params.total_size,
      effective_total_size: params.total_size,
      created_count: partial ? 1 : params.order_count,
      existing_count: 0,
      failed_count: partial ? 1 : 0,
      orders: [
        {
          index: 0,
          client_order_id: "20000000-0000-4000-8000-000000000001",
          parent_order_id: null,
          product_id: params.product_id,
          side: params.side,
          size: params.total_size / params.order_count,
          price: params.start_price,
          reveal_condition: params.reveal_condition,
          anchor_repricing_policy: params.anchor_repricing_policy ?? {
            enabled: false,
          },
          status: partial ? "failed" : "created",
          ...(partial ? { error: "simulated failure" } : {}),
        },
      ],
    },
  } as StealthCreateSpanResult;
}

class Gateway implements StrategyComposerGateway {
  public readonly planCalls: CreateSpanParams[] = [];
  public readonly singleCalls: CreateOrderParams[] = [];
  public readonly spanCalls: CreateSpanParams[] = [];
  public createSingleError: Error | null = null;
  public spanOutcomes: ("succeeded" | "partial")[] = ["succeeded"];

  public planStealthSpan(
    params: CreateSpanParams,
  ): Promise<StealthPlanSpanResult> {
    this.planCalls.push(params);
    return Promise.resolve(planResult(params));
  }

  public createStealthOrder(
    params: CreateOrderParams,
  ): Promise<StealthCreateResult> {
    this.singleCalls.push(params);
    if (this.createSingleError !== null) {
      return Promise.reject(this.createSingleError);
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
    this.spanCalls.push(params);
    return Promise.resolve(
      spanResult(params, this.spanOutcomes.shift() ?? "succeeded"),
    );
  }
}

function makeReady(controller: StrategyComposerController): void {
  controller.updateEnvironment({
    productIds: ["BTC-USD"],
    defaultProductId: "BTC-USD",
    connectionReady: true,
    engineState: "RUNNING",
    isAdmitting: true,
  });
}

function fillSingle(controller: StrategyComposerController): void {
  controller.updateDraftField("totalSize", "0.01");
  controller.updateDraftField("singleLimitPrice", "90000");
  controller.updateDraftField("priceThreshold", "89500");
}

function fillSpan(controller: StrategyComposerController): void {
  controller.updateDraftField("mode", "span");
  controller.updateDraftField("totalSize", "0.03");
  controller.updateDraftField("spanStartPrice", "90000");
  controller.updateDraftField("spanPriceStep", "100");
  controller.updateDraftField("spanOrderCount", "3");
  controller.updateDraftField("priceThreshold", "90000");
}

describe("strategy composer", () => {
  it("keeps safe defaults and serializes the complete supported policy contract", () => {
    const defaults = createDefaultComposerDraft("BTC-USD");
    expect(defaults).toMatchObject({
      spanOrderCount: "3",
      holdDurationSeconds: "0",
      followUpRevealDirection: "opposite",
      maxOrderReplacements: "0",
      targetMovement: "0",
      targetMovementType: "P",
    });

    const built = buildSingleComposerRequest(
      {
        ...defaults,
        totalSize: "1",
        singleLimitPrice: "100",
        priceThreshold: "99",
        targetMovement: "0.002",
        anchorEnabled: true,
      },
      IDS[0] ?? "10000000-0000-4000-8000-000000000001",
    );

    expect(built.ok).toBe(true);
    if (!built.ok) {
      throw new Error("Expected the supported composer policy to validate");
    }
    expect(built.request).toMatchObject({
      client_order_id: IDS[0],
      follow_up_reveal_direction: "opposite",
      max_order_replacements: 0,
      target_movement: 0.002,
      target_movement_type: "P",
      reveal_condition: {
        type: "price",
        hold_duration_seconds: 0,
      },
      anchor_repricing_policy: {
        enabled: true,
        reference_price_source: "midpoint",
        distance_type: "P",
        target_distance: 0.01,
        max_distance: 0.02,
        min_price_change: 0.01,
        max_step_per_reprice: 0,
        follow_up_retreat_distance: 0.0005,
        follow_up_retreat_jitter: 0.5,
      },
    });
  });

  it("freezes a review-bound single request and invalidates it on edit", async () => {
    const gateway = new Gateway();
    const controller = new StrategyComposerController(gateway, sequentialIds());
    makeReady(controller);
    fillSingle(controller);

    await controller.review();
    const review = controller.getState().review;
    expect(review?.mode).toBe("single");
    if (review?.mode !== "single") {
      throw new Error("Expected a single-order review");
    }
    expect(review.request.client_order_id).toBe(IDS[0]);
    expect(Object.isFrozen(review)).toBe(true);
    expect(Object.isFrozen(review.request)).toBe(true);
    expect(Object.isFrozen(review.request.reveal_condition)).toBe(true);

    controller.updateDraftField("singleLimitPrice", "89900");
    expect(controller.getState().phase).toBe("editing");
    expect(controller.getState().review).toBeNull();
    expect(review.request.limit_price).toBe(90_000);
  });

  it("rejects malformed tranche tokens instead of silently dropping them", async () => {
    const gateway = new Gateway();
    const controller = new StrategyComposerController(gateway, sequentialIds());
    makeReady(controller);
    fillSingle(controller);
    controller.updateDraftField("sizingType", "tranche");
    controller.updateDraftField("tranches", "0.25, not-a-number, 1");

    await controller.review();

    expect(controller.getState().review).toBeNull();
    expect(controller.getState().validationErrors).toContainEqual({
      field: "tranches",
      message:
        "Tranches must be strictly increasing cumulative fractions in (0, 1], ending at 1.",
    });
  });

  it("uses the canonical server plan and resumes a partial span with the same payload", async () => {
    const gateway = new Gateway();
    gateway.spanOutcomes = ["partial", "succeeded"];
    const controller = new StrategyComposerController(gateway, sequentialIds());
    makeReady(controller);
    fillSpan(controller);

    await controller.review();
    const review = controller.getState().review;
    expect(gateway.planCalls).toHaveLength(1);
    expect(review?.mode).toBe("span");
    if (review?.mode !== "span") {
      throw new Error("Expected a span review");
    }
    expect(review.request.span_id).toBe(IDS[0]);
    expect(review.plan).toEqual(planResult(review.request).span);
    expect(Object.isFrozen(review.plan.orders[0])).toBe(true);

    await controller.submitReviewed();
    expect(controller.getState().outcome?.kind).toBe("partial");
    expect(gateway.spanCalls).toHaveLength(1);

    await controller.resumePartialSpan();
    expect(controller.getState().outcome?.kind).toBe("succeeded");
    expect(gateway.spanCalls).toHaveLength(2);
    expect(gateway.spanCalls[0]).toBe(review.request);
    expect(gateway.spanCalls[1]).toBe(review.request);
    expect(gateway.spanCalls[1]?.span_id).toBe(IDS[0]);
  });

  it("does not submit while runtime admission is closed", async () => {
    const gateway = new Gateway();
    const controller = new StrategyComposerController(gateway, sequentialIds());
    controller.updateEnvironment({
      productIds: ["BTC-USD"],
      defaultProductId: "BTC-USD",
      connectionReady: true,
      engineState: "PAUSED",
      isAdmitting: false,
    });
    fillSingle(controller);
    await controller.review();

    await controller.submitReviewed();

    expect(gateway.singleCalls).toHaveLength(0);
    expect(controller.getState().outcome).toMatchObject({ kind: "not_sent" });
  });

  it("surfaces outcome-unknown and definitive rejection without automatic replay", async () => {
    const unknownGateway = new Gateway();
    unknownGateway.createSingleError = new OperatorOutcomeUnknownError(
      "v1.stealth.create",
      "transport lost",
    );
    const unknownController = new StrategyComposerController(
      unknownGateway,
      sequentialIds(),
    );
    makeReady(unknownController);
    fillSingle(unknownController);
    await unknownController.review();
    await unknownController.submitReviewed();
    expect(unknownController.getState().outcome?.kind).toBe("unknown");
    expect(unknownGateway.singleCalls).toHaveLength(1);

    const rejectedGateway = new Gateway();
    rejectedGateway.createSingleError = new OperatorRpcError({
      code: -32602,
      message: "invalid params",
      data: { reason: "invalid_params" },
    });
    const rejectedController = new StrategyComposerController(
      rejectedGateway,
      sequentialIds(),
    );
    makeReady(rejectedController);
    fillSingle(rejectedController);
    await rejectedController.review();
    await rejectedController.submitReviewed();
    expect(rejectedController.getState().outcome).toMatchObject({
      kind: "rejected",
      code: -32602,
    });
    expect(rejectedGateway.singleCalls).toHaveLength(1);
  });
});
