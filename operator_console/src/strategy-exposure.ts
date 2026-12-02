import type { OperatorStealthOrder } from "./protocol/generated/operator-api";

type UnknownRecord = Readonly<Record<string, unknown>>;

const ACTIVE_STATUSES = new Set([
  "HIDDEN",
  "PENDING",
  "TRIGGERED",
  "REVEALED",
]);

const TERMINAL_STATUSES = new Set(["CANCELLED", "EXECUTED", "ERROR"]);

export interface StrategyExposureState {
  readonly activeAutomation: boolean;
  readonly operatorCancellationRequested: boolean;
  readonly pendingRearm: boolean;
  readonly activePlacementClientOrderId: string | null;
  readonly activeExchangeOrderId: string | null;
  readonly unresolvedQuantity: boolean;
  readonly provenClosedExternalCancellation: boolean;
  readonly unresolvedExchangeExposure: boolean;
  readonly exchangeCancellationPending: boolean;
  readonly activeForOperator: boolean;
}

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function recordField(record: UnknownRecord, field: string): UnknownRecord | null {
  const value = record[field];
  return isRecord(value) ? value : null;
}

function stringField(record: UnknownRecord, field: string): string | null {
  const value = record[field];
  return typeof value === "string" && value !== "" ? value : null;
}

function finiteNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function anchorState(order: OperatorStealthOrder): UnknownRecord {
  return isRecord(order.anchor_repricing_state_json)
    ? order.anchor_repricing_state_json
    : {};
}

function provenClosedExternalCancellation(
  order: OperatorStealthOrder,
  state: UnknownRecord,
  pendingRearm: boolean,
  operatorCancellationRequested: boolean,
): boolean {
  const revealedOrders = order.revealed_orders;
  if (
    order.status !== "CANCELLED" ||
    operatorCancellationRequested ||
    pendingRearm ||
    state.active_placement_client_order_id !== null ||
    state.active_exchange_order_id !== null ||
    !Array.isArray(revealedOrders) ||
    revealedOrders.length !== 1
  ) {
    return false;
  }

  const placement = revealedOrders[0];
  return (
    isRecord(placement) &&
    placement.placement_success === true &&
    !placement.operator_cancel_supersession &&
    !placement.operator_cancel_consumed
  );
}

export function classifyStrategyExposure(
  order: OperatorStealthOrder,
): StrategyExposureState {
  const state = anchorState(order);
  const pendingRearmState = recordField(state, "pending_rearm");
  const pendingRearm = Boolean(state.pending_rearm);
  const operatorCancellationRequested =
    stringField(state, "operator_cancel_requested_at") !== null ||
    pendingRearmState?.return_to_hidden === false;
  const activePlacementClientOrderId = stringField(
    state,
    "active_placement_client_order_id",
  );
  const activeExchangeOrderId = stringField(
    state,
    "active_exchange_order_id",
  );
  const unresolvedQuantity =
    finiteNumber(order.revealed_size) > finiteNumber(order.executed_size);
  const provenClosed = provenClosedExternalCancellation(
    order,
    state,
    pendingRearm,
    operatorCancellationRequested,
  );
  const unresolvedExchangeExposure =
    activePlacementClientOrderId !== null ||
    activeExchangeOrderId !== null ||
    pendingRearm ||
    (unresolvedQuantity && !provenClosed);
  const stopped =
    operatorCancellationRequested ||
    (order.status !== undefined && TERMINAL_STATUSES.has(order.status));
  const exchangeCancellationPending = stopped && unresolvedExchangeExposure;
  const activeAutomation =
    order.status !== undefined && ACTIVE_STATUSES.has(order.status);

  return {
    activeAutomation,
    operatorCancellationRequested,
    pendingRearm,
    activePlacementClientOrderId,
    activeExchangeOrderId,
    unresolvedQuantity,
    provenClosedExternalCancellation: provenClosed,
    unresolvedExchangeExposure,
    exchangeCancellationPending,
    activeForOperator: activeAutomation || exchangeCancellationPending,
  };
}

export function isActiveStrategyOrder(order: OperatorStealthOrder): boolean {
  return classifyStrategyExposure(order).activeForOperator;
}

export function hasActiveStrategyAutomation(
  order: OperatorStealthOrder,
): boolean {
  return classifyStrategyExposure(order).activeAutomation;
}

export function isExchangeCancellationPending(
  order: OperatorStealthOrder,
): boolean {
  return classifyStrategyExposure(order).exchangeCancellationPending;
}

export function strategyDisplayStatus(order: OperatorStealthOrder): string {
  return isExchangeCancellationPending(order)
    ? "CANCEL PENDING"
    : (order.status ?? "UNKNOWN");
}

export function hasUnresolvedExchangeExposure(
  order: OperatorStealthOrder,
): boolean {
  return classifyStrategyExposure(order).unresolvedExchangeExposure;
}

export function isOperatorCancellationRequested(
  order: OperatorStealthOrder,
): boolean {
  return classifyStrategyExposure(order).operatorCancellationRequested;
}

export function hasPendingStrategyMutation(
  order: OperatorStealthOrder,
): boolean {
  const exposure = classifyStrategyExposure(order);
  return exposure.operatorCancellationRequested || exposure.pendingRearm;
}
