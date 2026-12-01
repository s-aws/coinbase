import type {
  EngineState,
  OperatorStealthOrder,
  StealthCancelResult,
  StealthMoveRevealedResult,
  StealthRehideResult,
  StealthRepriceNowResult,
} from "./protocol/generated/operator-api";
import type { ParamsFor } from "./protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export type StrategyInterventionKind =
  | "cancel"
  | "rehide"
  | "reprice"
  | "move";

export interface StrategyInterventionGateway {
  cancelStealthOrder(
    params: ParamsFor<"v1.stealth.cancel">,
  ): Promise<StealthCancelResult>;
  rehideStealthOrder(
    params: ParamsFor<"v1.stealth.rehide">,
  ): Promise<StealthRehideResult>;
  repriceStealthOrderNow(
    params: ParamsFor<"v1.stealth.reprice_now">,
  ): Promise<StealthRepriceNowResult>;
  moveRevealedStealthOrder(
    params: ParamsFor<"v1.stealth.move_revealed">,
  ): Promise<StealthMoveRevealedResult>;
}

export interface StrategyInterventionContext {
  readonly connectionReady: boolean;
  readonly engineState: EngineState | null;
  readonly isAdmitting: boolean;
  readonly selectedOrder: OperatorStealthOrder | null;
}

export interface InterventionAvailability {
  readonly enabled: boolean;
  readonly reason: string;
}

export type InterventionAvailabilityMap = Readonly<
  Record<StrategyInterventionKind, InterventionAvailability>
>;

export interface MoveInterventionDraft {
  readonly newLimitPrice: string;
  readonly notes: string;
}

export interface InterventionTargetSnapshot {
  readonly clientOrderId: string;
  readonly productId: string;
  readonly side: string;
  readonly status: string;
  readonly limitPrice: number | null;
  readonly executedSize: number;
}

interface InterventionReviewBase {
  readonly target: InterventionTargetSnapshot;
  readonly fingerprint: string;
  readonly warning: string;
}

export type StrategyInterventionReview =
  | (InterventionReviewBase & {
      readonly kind: "cancel";
      readonly request: ParamsFor<"v1.stealth.cancel">;
    })
  | (InterventionReviewBase & {
      readonly kind: "rehide";
      readonly request: ParamsFor<"v1.stealth.rehide">;
    })
  | (InterventionReviewBase & {
      readonly kind: "reprice";
      readonly request: ParamsFor<"v1.stealth.reprice_now">;
    })
  | (InterventionReviewBase & {
      readonly kind: "move";
      readonly request: ParamsFor<"v1.stealth.move_revealed">;
    });

export type StrategyInterventionOutcomeKind =
  | "succeeded"
  | "accepted_pending"
  | "not_sent"
  | "rejected"
  | "unknown";

export interface StrategyInterventionOutcome {
  readonly kind: StrategyInterventionOutcomeKind;
  readonly title: string;
  readonly detail: string;
  readonly evidence: readonly Readonly<{
    label: string;
    value: string;
  }>[];
  readonly retryExactReview: boolean;
}

export type StrategyInterventionPhase =
  | "idle"
  | "reviewing"
  | "submitting"
  | "outcome";

export interface StrategyInterventionState {
  readonly phase: StrategyInterventionPhase;
  readonly context: StrategyInterventionContext;
  readonly availability: InterventionAvailabilityMap;
  readonly moveDraft: MoveInterventionDraft;
  readonly review: StrategyInterventionReview | null;
  readonly outcome: StrategyInterventionOutcome | null;
  readonly validationError: string | null;
}

type StrategyInterventionListener = (
  state: StrategyInterventionState,
) => void;

const ACTIVE_STATUSES = new Set([
  "HIDDEN",
  "PENDING",
  "TRIGGERED",
  "REVEALED",
]);

const EMPTY_CONTEXT: StrategyInterventionContext = {
  connectionReady: false,
  engineState: null,
  isAdmitting: false,
  selectedOrder: null,
};

const WARNINGS: Readonly<Record<StrategyInterventionKind, string>> = {
  cancel:
    "Automation stops durably before withdrawal is requested. A live exchange placement can remain pending until authoritative cancellation evidence arrives.",
  rehide:
    "The live placement is withdrawn and the same logical order restarts its existing reveal condition. Acceptance does not mean the order is hidden yet.",
  reprice:
    "This runs one manual anchor-reprice pass. A successful response can report that no eligible placement was processed.",
  move:
    "This is an audited cancel-and-replace. If transport is lost after submission, do not retry until authoritative placement evidence resolves the outcome.",
};

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function recordField(
  value: unknown,
  field: string,
): Readonly<Record<string, unknown>> | null {
  return isRecord(value) && isRecord(value[field]) ? value[field] : null;
}

function stringField(value: unknown, field: string): string | null {
  if (!isRecord(value)) {
    return null;
  }
  const fieldValue = value[field];
  return typeof fieldValue === "string" && fieldValue !== ""
    ? fieldValue
    : null;
}

function numberValue(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value)
    ? value
    : fallback;
}

function anchorState(
  order: OperatorStealthOrder,
): Readonly<Record<string, unknown>> {
  return isRecord(order.anchor_repricing_state_json)
    ? order.anchor_repricing_state_json
    : {};
}

function operatorCancellationRequested(order: OperatorStealthOrder): boolean {
  const state = anchorState(order);
  const pendingRearm = recordField(state, "pending_rearm");
  return (
    stringField(state, "operator_cancel_requested_at") !== null ||
    pendingRearm?.return_to_hidden === false
  );
}

function mutationPending(order: OperatorStealthOrder): boolean {
  const state = anchorState(order);
  return (
    operatorCancellationRequested(order) ||
    recordField(state, "pending_rearm") !== null
  );
}

function unresolvedExchangeExposure(order: OperatorStealthOrder): boolean {
  const state = anchorState(order);
  return (
    stringField(state, "active_placement_client_order_id") !== null ||
    stringField(state, "active_exchange_order_id") !== null ||
    recordField(state, "pending_rearm") !== null ||
    numberValue(order.revealed_size) > numberValue(order.executed_size)
  );
}

function isActive(order: OperatorStealthOrder): boolean {
  return order.status !== undefined && ACTIVE_STATUSES.has(order.status);
}

function anchorRepricingEnabled(order: OperatorStealthOrder): boolean {
  return (
    isRecord(order.anchor_repricing_policy_json) &&
    order.anchor_repricing_policy_json.enabled === true
  );
}

function disabled(reason: string): InterventionAvailability {
  return { enabled: false, reason };
}

function enabled(reason: string): InterventionAvailability {
  return { enabled: true, reason };
}

function commonOriginatingGate(
  context: StrategyInterventionContext,
): InterventionAvailability | null {
  if (!context.connectionReady) {
    return disabled("The operator session is not live.");
  }
  if (context.engineState !== "RUNNING" || !context.isAdmitting) {
    return disabled("This intervention requires RUNNING admission.");
  }
  return null;
}

export function buildInterventionAvailability(
  context: StrategyInterventionContext,
): InterventionAvailabilityMap {
  const order = context.selectedOrder;
  if (order === null) {
    const noSelection = disabled("Select a logical strategy order first.");
    return {
      cancel: noSelection,
      rehide: noSelection,
      reprice: noSelection,
      move: noSelection,
    };
  }

  let cancel: InterventionAvailability;
  if (!context.connectionReady) {
    cancel = disabled("The operator session is not live.");
  } else if (context.engineState === null || context.engineState === "STOPPED") {
    cancel = disabled("Cancellation is unavailable after runtime stop.");
  } else if (operatorCancellationRequested(order)) {
    cancel = disabled("Operator cancellation is already pending.");
  } else if (!isActive(order) && !unresolvedExchangeExposure(order)) {
    cancel = disabled("This order has no active automation or unresolved exposure.");
  } else {
    cancel = enabled("Stop automation and request managed withdrawal.");
  }

  const originatingGate = commonOriginatingGate(context);
  let rehide: InterventionAvailability;
  if (originatingGate !== null) {
    rehide = originatingGate;
  } else if (order.status !== "REVEALED") {
    rehide = disabled("Only a revealed order can be rehidden.");
  } else if (mutationPending(order)) {
    rehide = disabled("Another withdrawal or rearm operation is pending.");
  } else if (numberValue(order.executed_size) > 0) {
    rehide = disabled("A revealed order with executed quantity cannot be rehidden.");
  } else {
    rehide = enabled("Withdraw and re-arm the same logical order.");
  }

  let move: InterventionAvailability;
  if (originatingGate !== null) {
    move = originatingGate;
  } else if (order.status !== "REVEALED") {
    move = disabled("Only a revealed order can be moved.");
  } else if (mutationPending(order)) {
    move = disabled("Another withdrawal or rearm operation is pending.");
  } else {
    move = enabled("Review an audited cancel-and-replace move.");
  }

  let reprice: InterventionAvailability;
  if (originatingGate !== null) {
    reprice = originatingGate;
  } else if (!isActive(order)) {
    reprice = disabled("Manual repricing requires an active strategy order.");
  } else if (!anchorRepricingEnabled(order)) {
    reprice = disabled("Anchor repricing is not enabled for this order.");
  } else if (mutationPending(order)) {
    reprice = disabled("Another withdrawal or rearm operation is pending.");
  } else {
    reprice = enabled("Run one manual anchor-reprice pass.");
  }

  return { cancel, rehide, reprice, move };
}

function operationalFingerprint(order: OperatorStealthOrder): string {
  const state = anchorState(order);
  return JSON.stringify({
    client_order_id: order.client_order_id,
    status: order.status ?? null,
    limit_price: order.limit_price ?? null,
    revealed_size: order.revealed_size ?? null,
    executed_size: order.executed_size ?? null,
    remaining_size: order.remaining_size ?? null,
    anchor_enabled: anchorRepricingEnabled(order),
    operator_cancel_requested_at:
      stringField(state, "operator_cancel_requested_at"),
    active_placement_client_order_id: stringField(
      state,
      "active_placement_client_order_id",
    ),
    active_exchange_order_id: stringField(state, "active_exchange_order_id"),
    pending_rearm: recordField(state, "pending_rearm"),
  });
}

function targetSnapshot(
  order: OperatorStealthOrder,
): InterventionTargetSnapshot {
  return {
    clientOrderId: order.client_order_id,
    productId: order.product_id ?? "Unknown product",
    side: order.side ?? "Unknown side",
    status: order.status ?? "Unknown status",
    limitPrice:
      typeof order.limit_price === "number" && Number.isFinite(order.limit_price)
        ? order.limit_price
        : null,
    executedSize: numberValue(order.executed_size),
  };
}

function deepFreeze<T>(value: T): T {
  if (typeof value !== "object" || value === null || Object.isFrozen(value)) {
    return value;
  }
  for (const child of Object.values(value)) {
    deepFreeze(child);
  }
  return Object.freeze(value);
}

function rpcErrorDetail(error: OperatorRpcError): string {
  if (!isRecord(error.data)) {
    return error.message;
  }
  const reason = stringField(error.data, "reason");
  const stage = stringField(error.data, "stage");
  const suffix = [reason, stage === null ? null : `stage ${stage}`]
    .filter((value): value is string => value !== null)
    .join(" · ");
  return suffix === "" ? error.message : `${error.message} (${suffix})`;
}

function emptyEvidence(): readonly Readonly<{ label: string; value: string }>[] {
  return [];
}

export class StrategyInterventionController {
  readonly #gateway: StrategyInterventionGateway;
  readonly #listeners = new Set<StrategyInterventionListener>();
  #state: StrategyInterventionState;

  public constructor(gateway: StrategyInterventionGateway) {
    this.#gateway = gateway;
    this.#state = {
      phase: "idle",
      context: EMPTY_CONTEXT,
      availability: buildInterventionAvailability(EMPTY_CONTEXT),
      moveDraft: { newLimitPrice: "", notes: "" },
      review: null,
      outcome: null,
      validationError: null,
    };
  }

  public getState(): StrategyInterventionState {
    return this.#state;
  }

  public subscribe(listener: StrategyInterventionListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateContext(context: StrategyInterventionContext): void {
    const previousOrderId = this.#state.context.selectedOrder?.client_order_id;
    const nextOrderId = context.selectedOrder?.client_order_id;
    const selectionChanged = previousOrderId !== nextOrderId;
    let review = this.#state.review;
    let phase = this.#state.phase;
    let validationError = this.#state.validationError;
    let outcome = this.#state.outcome;
    let moveDraft = this.#state.moveDraft;

    if (selectionChanged && phase === "idle") {
      moveDraft = {
        newLimitPrice:
          context.selectedOrder?.limit_price === undefined
            ? ""
            : String(context.selectedOrder.limit_price),
        notes: "",
      };
      validationError = null;
    }

    if (review !== null && phase === "reviewing") {
      const currentFingerprint =
        context.selectedOrder === null
          ? null
          : operationalFingerprint(context.selectedOrder);
      if (
        nextOrderId !== review.target.clientOrderId ||
        currentFingerprint !== review.fingerprint
      ) {
        review = null;
        phase = "idle";
        outcome = null;
        validationError =
          "Authoritative order evidence changed before submission. Review the action again.";
        moveDraft = {
          newLimitPrice:
            context.selectedOrder?.limit_price === undefined
              ? ""
              : String(context.selectedOrder.limit_price),
          notes: "",
        };
      }
    }

    this.#state = {
      ...this.#state,
      context,
      availability: buildInterventionAvailability(context),
      moveDraft,
      review,
      phase,
      outcome,
      validationError,
    };
    this.#emit();
  }

  public updateMoveDraft(
    field: keyof MoveInterventionDraft,
    value: string,
  ): void {
    const reviewingMove = this.#state.review?.kind === "move";
    this.#state = {
      ...this.#state,
      phase: reviewingMove ? "idle" : this.#state.phase,
      moveDraft: { ...this.#state.moveDraft, [field]: value },
      review: reviewingMove ? null : this.#state.review,
      outcome: reviewingMove ? null : this.#state.outcome,
      validationError: null,
    };
    this.#emit();
  }

  public review(kind: StrategyInterventionKind): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const gate = this.#state.availability[kind];
    const order = this.#state.context.selectedOrder;
    if (!gate.enabled || order === null) {
      this.#state = {
        ...this.#state,
        phase: "idle",
        review: null,
        outcome: null,
        validationError: gate.reason,
      };
      this.#emit();
      return;
    }

    const base: InterventionReviewBase = {
      target: targetSnapshot(order),
      fingerprint: operationalFingerprint(order),
      warning: WARNINGS[kind],
    };
    let review: StrategyInterventionReview;
    switch (kind) {
      case "cancel":
        review = {
          ...base,
          kind,
          request: { client_order_id: order.client_order_id },
        };
        break;
      case "rehide":
        review = {
          ...base,
          kind,
          request: { client_order_id: order.client_order_id },
        };
        break;
      case "reprice":
        review = {
          ...base,
          kind,
          request: { client_order_id: order.client_order_id },
        };
        break;
      case "move": {
        const newLimitPrice = Number(this.#state.moveDraft.newLimitPrice);
        if (!Number.isFinite(newLimitPrice) || newLimitPrice <= 0) {
          this.#state = {
            ...this.#state,
            review: null,
            outcome: null,
            validationError: "Move price must be a finite number greater than zero.",
          };
          this.#emit();
          return;
        }
        const notes = this.#state.moveDraft.notes.trim();
        review = {
          ...base,
          kind,
          request: {
            client_order_id: order.client_order_id,
            new_limit_price: newLimitPrice,
            reason: "manual_user_move",
            ...(notes === "" ? {} : { notes }),
          },
        };
        break;
      }
    }

    this.#state = {
      ...this.#state,
      phase: "reviewing",
      review: deepFreeze(review),
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public cancelReview(): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    this.#state = {
      ...this.#state,
      phase: "idle",
      review: null,
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public dismissOutcome(): void {
    if (this.#state.phase !== "outcome") {
      return;
    }
    const selectedLimitPrice = this.#state.context.selectedOrder?.limit_price;
    this.#state = {
      ...this.#state,
      phase: "idle",
      moveDraft: {
        newLimitPrice:
          selectedLimitPrice === undefined ? "" : String(selectedLimitPrice),
        notes: "",
      },
      review: null,
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public async submitReviewed(): Promise<void> {
    const review = this.#state.review;
    if (review === null || this.#state.phase !== "reviewing") {
      return;
    }

    const order = this.#state.context.selectedOrder;
    const currentFingerprint =
      order === null ? null : operationalFingerprint(order);
    if (
      order?.client_order_id !== review.target.clientOrderId ||
      currentFingerprint !== review.fingerprint
    ) {
      this.#state = {
        ...this.#state,
        phase: "idle",
        review: null,
        outcome: null,
        validationError:
          "Authoritative order evidence changed before submission. Review the action again.",
      };
      this.#emit();
      return;
    }

    const gate = buildInterventionAvailability(this.#state.context)[review.kind];
    if (!gate.enabled) {
      this.#state = {
        ...this.#state,
        outcome: {
          kind: "not_sent",
          title: "Request not sent",
          detail: gate.reason,
          evidence: emptyEvidence(),
          retryExactReview: true,
        },
        validationError: null,
      };
      this.#emit();
      return;
    }

    this.#state = {
      ...this.#state,
      phase: "submitting",
      outcome: null,
      validationError: null,
    };
    this.#emit();

    try {
      const outcome = await this.#submit(review);
      this.#state = {
        ...this.#state,
        phase: "outcome",
        outcome,
      };
    } catch (error) {
      this.#state = this.#stateForError(error);
    }
    this.#emit();
  }

  async #submit(
    review: StrategyInterventionReview,
  ): Promise<StrategyInterventionOutcome> {
    switch (review.kind) {
      case "cancel": {
        const result = await this.#gateway.cancelStealthOrder(review.request);
        return {
          kind: result.outcome,
          title:
            result.outcome === "accepted_pending"
              ? "Cancellation accepted; exchange confirmation pending"
              : "Cancellation confirmed",
          detail: result.message,
          evidence: [
            { label: "Logical client ID", value: result.client_order_id },
            {
              label: "Exchange cancellation",
              value: result.exchange_cancel_pending ? "Pending" : "Settled",
            },
          ],
          retryExactReview: false,
        };
      }
      case "rehide": {
        const result = await this.#gateway.rehideStealthOrder(review.request);
        return {
          kind: "accepted_pending",
          title: "Rehide accepted; withdrawal confirmation pending",
          detail: result.message,
          evidence: [
            { label: "Logical client ID", value: result.client_order_id },
          ],
          retryExactReview: false,
        };
      }
      case "reprice": {
        const result = await this.#gateway.repriceStealthOrderNow(review.request);
        return {
          kind: "succeeded",
          title:
            result.processed === 0
              ? "Reprice pass completed; no placement changed"
              : "Manual reprice completed",
          detail:
            result.processed === 0
              ? "The authoritative command completed without processing an eligible placement."
              : `${result.processed} placement${result.processed === 1 ? "" : "s"} processed.`,
          evidence: [
            { label: "Logical client ID", value: result.client_order_id },
            { label: "Processed", value: String(result.processed) },
          ],
          retryExactReview: false,
        };
      }
      case "move": {
        const result = await this.#gateway.moveRevealedStealthOrder(
          review.request,
        );
        return {
          kind: "succeeded",
          title: "Revealed placement moved",
          detail:
            "The server completed the audited cancel-and-replace operation. Continue to rely on projections for subsequent exchange state.",
          evidence: [
            { label: "Logical client ID", value: result.client_order_id },
            {
              label: "New placement client ID",
              value: result.new_placement_client_order_id,
            },
            {
              label: "New exchange order ID",
              value: result.new_exchange_order_id ?? "Not yet available",
            },
            {
              label: "Submitted price",
              value: String(result.new_submitted_price),
            },
          ],
          retryExactReview: false,
        };
      }
    }
  }

  #stateForError(error: unknown): StrategyInterventionState {
    if (error instanceof OperatorRequestNotSentError) {
      return {
        ...this.#state,
        phase: "reviewing",
        outcome: {
          kind: "not_sent",
          title: "Request not sent",
          detail: error.message,
          evidence: emptyEvidence(),
          retryExactReview: true,
        },
      };
    }
    if (error instanceof OperatorOutcomeUnknownError) {
      return {
        ...this.#state,
        phase: "outcome",
        outcome: {
          kind: "unknown",
          title: "Outcome unknown",
          detail:
            `${error.message} Do not retry. Inspect the authoritative strategy and placement evidence first.`,
          evidence: emptyEvidence(),
          retryExactReview: false,
        },
      };
    }
    if (error instanceof OperatorRpcError) {
      return {
        ...this.#state,
        phase: "outcome",
        outcome: {
          kind: "rejected",
          title: "Server rejected the intervention",
          detail: rpcErrorDetail(error),
          evidence: emptyEvidence(),
          retryExactReview: false,
        },
      };
    }
    const detail = error instanceof Error ? error.message : String(error);
    return {
      ...this.#state,
      phase: "outcome",
      outcome: {
        kind: "unknown",
        title: "Outcome unknown",
        detail:
          `${detail}. The client cannot prove whether the command completed. Do not retry until projections resolve it.`,
        evidence: emptyEvidence(),
        retryExactReview: false,
      },
    };
  }

  #emit(): void {
    for (const listener of this.#listeners) {
      listener(this.#state);
    }
  }
}
