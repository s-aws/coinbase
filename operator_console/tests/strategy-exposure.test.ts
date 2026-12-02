import { describe, expect, it } from "vitest";

import type { OperatorStealthOrder } from "../src/protocol/generated/operator-api";
import {
  classifyStrategyExposure,
  isActiveStrategyOrder,
  isExchangeCancellationPending,
} from "../src/strategy-exposure";

function cancelledOrder(
  overrides: Readonly<Record<string, unknown>> = {},
): OperatorStealthOrder {
  return {
    client_order_id: "10000000-0000-4000-8000-000000000001",
    status: "CANCELLED",
    revealed_size: 20,
    executed_size: 0,
    anchor_repricing_state_json: {
      active_placement_client_order_id: null,
      active_exchange_order_id: null,
    },
    revealed_orders: [{ placement_success: true }],
    ...overrides,
  };
}

describe("strategy exposure classification", () => {
  it.each([
    ["confirmed external cancel", {}, false, false],
    ["confirmed partial cancel", { executed_size: 3 }, false, false],
    [
      "operator stop with unresolved quantity",
      {
        anchor_repricing_state_json: {
          active_placement_client_order_id: null,
          active_exchange_order_id: null,
          operator_cancel_requested_at: "2026-10-19T14:00:00Z",
        },
      },
      true,
      true,
    ],
    [
      "pending operator cancel",
      { anchor_repricing_state_json: { pending_rearm: { return_to_hidden: false } } },
      true,
      true,
    ],
    [
      "pending rehide",
      { anchor_repricing_state_json: { pending_rearm: { return_to_hidden: true } } },
      true,
      true,
    ],
    [
      "active placement",
      {
        anchor_repricing_state_json: {
          active_placement_client_order_id:
            "11111111-2222-4333-8444-555555555555",
        },
      },
      true,
      true,
    ],
    [
      "active exchange order",
      {
        anchor_repricing_state_json: {
          active_exchange_order_id: "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        },
      },
      true,
      true,
    ],
    ["missing identities", { anchor_repricing_state_json: {} }, true, true],
    [
      "missing exchange identity",
      {
        anchor_repricing_state_json: {
          active_placement_client_order_id: null,
        },
      },
      true,
      true,
    ],
    [
      "empty identities",
      {
        anchor_repricing_state_json: {
          active_placement_client_order_id: "",
          active_exchange_order_id: "",
        },
      },
      true,
      true,
    ],
    ["missing placement history", { revealed_orders: null }, true, true],
    ["unknown placement outcome", { revealed_orders: [{}] }, true, true],
    [
      "multiple placements",
      {
        revealed_orders: [
          { placement_success: true },
          { placement_success: true },
        ],
      },
      true,
      true,
    ],
    [
      "legacy operator cancel",
      {
        revealed_orders: [
          { placement_success: true, operator_cancel_consumed: true },
        ],
      },
      true,
      true,
    ],
    ["error with exposure", { status: "ERROR" }, true, true],
    ["executed with exposure", { status: "EXECUTED" }, true, true],
    ["hidden automation active", { status: "HIDDEN" }, false, true],
  ])(
    "preserves %s",
    (
      _label,
      overrides,
      expectedCancellationPending,
      expectedActive,
    ) => {
      const order = cancelledOrder(overrides);

      expect(isExchangeCancellationPending(order)).toBe(
        expectedCancellationPending,
      );
      expect(isActiveStrategyOrder(order)).toBe(expectedActive);
    },
  );

  it("distinguishes a proven external close from ambiguous quantity", () => {
    const closed = classifyStrategyExposure(cancelledOrder());
    const ambiguous = classifyStrategyExposure(
      cancelledOrder({ anchor_repricing_state_json: {} }),
    );

    expect(closed).toMatchObject({
      provenClosedExternalCancellation: true,
      unresolvedQuantity: true,
      unresolvedExchangeExposure: false,
    });
    expect(ambiguous).toMatchObject({
      provenClosedExternalCancellation: false,
      unresolvedQuantity: true,
      unresolvedExchangeExposure: true,
    });
  });

  it("treats malformed pending-rearm evidence conservatively", () => {
    const exposure = classifyStrategyExposure(
      cancelledOrder({
        revealed_size: 0,
        anchor_repricing_state_json: {
          active_placement_client_order_id: null,
          active_exchange_order_id: null,
          pending_rearm: "malformed",
        },
      }),
    );

    expect(exposure).toMatchObject({
      pendingRearm: true,
      provenClosedExternalCancellation: false,
      unresolvedExchangeExposure: true,
      exchangeCancellationPending: true,
      activeForOperator: true,
    });
  });
});
