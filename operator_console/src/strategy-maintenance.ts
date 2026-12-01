import type {
  EngineState,
  OperatorStealthOrder,
  StealthUpdatePriceConditionResult,
  StrategyUpdateReplacementLimitResult,
  StrategyUpdateTargetResult,
  TargetMovementType,
} from "./protocol/generated/operator-api";
import type { ParamsFor } from "./protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export type StrategyMaintenanceKind = "target" | "replacement" | "price";

export interface StrategyMaintenanceGateway {
  updateStrategyTarget(
    params: ParamsFor<"v1.strategy.update_target">,
  ): Promise<StrategyUpdateTargetResult>;
  updateStrategyReplacementLimit(
    params: ParamsFor<"v1.strategy.update_replacement_limit">,
  ): Promise<StrategyUpdateReplacementLimitResult>;
  updateStealthPriceCondition(
    params: ParamsFor<"v1.stealth.update_price_condition">,
  ): Promise<StealthUpdatePriceConditionResult>;
}

export interface StrategyMaintenanceContext {
  readonly connectionReady: boolean;
  readonly engineState: EngineState | null;
  readonly rootOrder: OperatorStealthOrder | null;
}

export interface StrategyMaintenanceAvailability {
  readonly enabled: boolean;
  readonly reason: string;
}

export type StrategyMaintenanceAvailabilityMap = Readonly<
  Record<StrategyMaintenanceKind, StrategyMaintenanceAvailability>
>;

export interface StrategyMaintenanceDraft {
  readonly targetMovement: string;
  readonly targetMovementType: TargetMovementType;
  readonly replacementLimit: string;
  readonly priceThreshold: string;
  readonly holdDurationSeconds: string;
}

export interface StrategyMaintenanceTargetSnapshot {
  readonly clientOrderId: string;
  readonly productId: string;
  readonly side: string;
  readonly status: string;
  readonly updatedAt: string | null;
}

interface StrategyMaintenanceReviewBase {
  readonly target: StrategyMaintenanceTargetSnapshot;
  readonly fingerprint: string;
  readonly warning: string;
}

export type StrategyMaintenanceReview =
  | (StrategyMaintenanceReviewBase & {
      readonly kind: "target";
      readonly request: ParamsFor<"v1.strategy.update_target">;
    })
  | (StrategyMaintenanceReviewBase & {
      readonly kind: "replacement";
      readonly request: ParamsFor<"v1.strategy.update_replacement_limit">;
    })
  | (StrategyMaintenanceReviewBase & {
      readonly kind: "price";
      readonly request: ParamsFor<"v1.stealth.update_price_condition">;
    });

export type StrategyMaintenanceOutcomeKind =
  | "succeeded"
  | "not_sent"
  | "rejected"
  | "unknown";

export interface StrategyMaintenanceOutcome {
  readonly kind: StrategyMaintenanceOutcomeKind;
  readonly title: string;
  readonly detail: string;
  readonly evidence: readonly Readonly<{
    label: string;
    value: string;
  }>[];
  readonly retryExactReview: boolean;
}

export type StrategyMaintenancePhase =
  | "idle"
  | "reviewing"
  | "submitting"
  | "outcome";

export interface StrategyMaintenanceState {
  readonly phase: StrategyMaintenancePhase;
  readonly context: StrategyMaintenanceContext;
  readonly availability: StrategyMaintenanceAvailabilityMap;
  readonly draft: StrategyMaintenanceDraft;
  readonly review: StrategyMaintenanceReview | null;
  readonly outcome: StrategyMaintenanceOutcome | null;
  readonly validationError: string | null;
}

type StrategyMaintenanceListener = (state: StrategyMaintenanceState) => void;

const EMPTY_CONTEXT: StrategyMaintenanceContext = {
  connectionReady: false,
  engineState: null,
  rootOrder: null,
};

const EMPTY_DRAFT: StrategyMaintenanceDraft = {
  targetMovement: "",
  targetMovementType: "P",
  replacementLimit: "",
  priceThreshold: "",
  holdDurationSeconds: "",
};

const WARNINGS: Readonly<Record<StrategyMaintenanceKind, string>> = {
  target:
    "This changes future root-owned planning only. It does not rewrite existing placements, committed children, or fills.",
  replacement:
    "This changes the future replacement ceiling only. The consumed replacement count is not reset or rewritten.",
  price:
    "This changes the root price reveal condition and its eligible materializations. Re-check the strategy family after the projection refreshes.",
};

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function nonNegativeInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0
    ? value
    : null;
}

function revealCondition(
  order: OperatorStealthOrder,
): Readonly<Record<string, unknown>> {
  return isRecord(order.reveal_condition_json)
    ? order.reveal_condition_json
    : {};
}

function isPriceCondition(order: OperatorStealthOrder): boolean {
  const projectedType = order.reveal_condition_type?.toLowerCase();
  const embeddedType = revealCondition(order).type;
  return projectedType === "price" || embeddedType === "price";
}

function targetMovementType(order: OperatorStealthOrder): TargetMovementType {
  return order.target_movement_type === "A" ? "A" : "P";
}

function draftForRoot(
  order: OperatorStealthOrder | null,
): StrategyMaintenanceDraft {
  if (order === null) {
    return EMPTY_DRAFT;
  }
  const condition = revealCondition(order);
  const threshold = finiteNumber(condition.price_threshold);
  const holdDuration = nonNegativeInteger(condition.hold_duration_seconds);
  return {
    targetMovement:
      finiteNumber(order.target_movement) === null
        ? ""
        : String(order.target_movement),
    targetMovementType: targetMovementType(order),
    replacementLimit:
      nonNegativeInteger(order.max_order_replacements) === null
        ? ""
        : String(order.max_order_replacements),
    priceThreshold: threshold === null ? "" : String(threshold),
    holdDurationSeconds:
      holdDuration === null ? "" : String(holdDuration),
  };
}

function disabled(reason: string): StrategyMaintenanceAvailability {
  return { enabled: false, reason };
}

function enabled(reason: string): StrategyMaintenanceAvailability {
  return { enabled: true, reason };
}

function commonAvailability(
  context: StrategyMaintenanceContext,
): StrategyMaintenanceAvailability | null {
  if (!context.connectionReady) {
    return disabled("The operator session is not live.");
  }
  if (context.engineState !== "RUNNING" && context.engineState !== "PAUSED") {
    return disabled("Strategy maintenance requires a RUNNING or PAUSED runtime.");
  }
  if (context.rootOrder === null) {
    return disabled("Select a strategy family with an available original root.");
  }
  if (context.rootOrder.parent_client_order_id != null) {
    return disabled("Strategy maintenance must target the original root client_order_id.");
  }
  return null;
}

export function buildStrategyMaintenanceAvailability(
  context: StrategyMaintenanceContext,
): StrategyMaintenanceAvailabilityMap {
  const common = commonAvailability(context);
  if (common !== null) {
    return { target: common, replacement: common, price: common };
  }
  const root = context.rootOrder;
  if (root === null) {
    const unavailable = disabled("Select a strategy family first.");
    return { target: unavailable, replacement: unavailable, price: unavailable };
  }
  return {
    target: enabled("Review the future root target movement."),
    replacement: enabled("Review the future root replacement ceiling."),
    price: isPriceCondition(root)
      ? enabled("Review the root price threshold and hold duration.")
      : disabled("This root does not use a price reveal condition."),
  };
}

function maintenanceFingerprint(order: OperatorStealthOrder): string {
  return JSON.stringify({
    client_order_id: order.client_order_id,
    parent_client_order_id: order.parent_client_order_id ?? null,
    status: order.status ?? null,
    updated_at: order.updated_at ?? null,
    target_movement: order.target_movement ?? null,
    target_movement_type: order.target_movement_type ?? null,
    max_order_replacements: order.max_order_replacements ?? null,
    reveal_condition_type: order.reveal_condition_type ?? null,
    reveal_condition_json: order.reveal_condition_json ?? null,
  });
}

function targetSnapshot(
  order: OperatorStealthOrder,
): StrategyMaintenanceTargetSnapshot {
  return {
    clientOrderId: order.client_order_id,
    productId: order.product_id ?? "Unknown product",
    side: order.side ?? "Unknown side",
    status: order.status ?? "Unknown status",
    updatedAt: order.updated_at ?? null,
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
  const reason =
    typeof error.data.reason === "string" ? error.data.reason : null;
  const stage = typeof error.data.stage === "string" ? error.data.stage : null;
  const suffix = [reason, stage === null ? null : `stage ${stage}`]
    .filter((value): value is string => value !== null)
    .join(" · ");
  return suffix === "" ? error.message : `${error.message} (${suffix})`;
}

function emptyEvidence(): readonly Readonly<{ label: string; value: string }>[] {
  return [];
}

export class StrategyMaintenanceController {
  readonly #gateway: StrategyMaintenanceGateway;
  readonly #listeners = new Set<StrategyMaintenanceListener>();
  #state: StrategyMaintenanceState;

  public constructor(gateway: StrategyMaintenanceGateway) {
    this.#gateway = gateway;
    this.#state = {
      phase: "idle",
      context: EMPTY_CONTEXT,
      availability: buildStrategyMaintenanceAvailability(EMPTY_CONTEXT),
      draft: EMPTY_DRAFT,
      review: null,
      outcome: null,
      validationError: null,
    };
  }

  public getState(): StrategyMaintenanceState {
    return this.#state;
  }

  public subscribe(listener: StrategyMaintenanceListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateContext(context: StrategyMaintenanceContext): void {
    const previousRoot = this.#state.context.rootOrder;
    const previousRootId = previousRoot?.client_order_id;
    const nextRootId = context.rootOrder?.client_order_id;
    const selectionChanged = previousRootId !== nextRootId;
    const evidenceChanged =
      previousRoot !== null &&
      context.rootOrder !== null &&
      maintenanceFingerprint(previousRoot) !==
        maintenanceFingerprint(context.rootOrder);
    let phase = this.#state.phase;
    let draft = this.#state.draft;
    let review = this.#state.review;
    let outcome = this.#state.outcome;
    let validationError = this.#state.validationError;

    if ((selectionChanged || evidenceChanged) && phase === "idle") {
      draft = draftForRoot(context.rootOrder);
      validationError = null;
    }

    if (review !== null && phase === "reviewing") {
      const fingerprint =
        context.rootOrder === null
          ? null
          : maintenanceFingerprint(context.rootOrder);
      if (
        nextRootId !== review.target.clientOrderId ||
        fingerprint !== review.fingerprint
      ) {
        phase = "idle";
        draft = draftForRoot(context.rootOrder);
        review = null;
        outcome = null;
        validationError =
          "Authoritative root strategy evidence changed before submission. Review the edit again.";
      }
    }

    this.#state = {
      ...this.#state,
      phase,
      context,
      availability: buildStrategyMaintenanceAvailability(context),
      draft,
      review,
      outcome,
      validationError,
    };
    this.#emit();
  }

  public updateDraft(
    field: keyof StrategyMaintenanceDraft,
    value: string,
  ): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    if (field === "targetMovementType" && value !== "P" && value !== "A") {
      return;
    }
    const draft = {
      ...this.#state.draft,
      [field]: value,
    };
    this.#state = {
      ...this.#state,
      phase: this.#state.review === null ? this.#state.phase : "idle",
      draft,
      review: null,
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public review(kind: StrategyMaintenanceKind): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const gate = this.#state.availability[kind];
    const root = this.#state.context.rootOrder;
    if (!gate.enabled || root === null) {
      this.#setValidationError(gate.reason);
      return;
    }

    const base: StrategyMaintenanceReviewBase = {
      target: targetSnapshot(root),
      fingerprint: maintenanceFingerprint(root),
      warning: WARNINGS[kind],
    };
    let review: StrategyMaintenanceReview;
    switch (kind) {
      case "target": {
        const movementText = this.#state.draft.targetMovement.trim();
        const movement = Number(movementText);
        if (
          movementText === "" ||
          !Number.isFinite(movement) ||
          movement < 0
        ) {
          this.#setValidationError(
            "Target movement must be a finite non-negative number.",
          );
          return;
        }
        review = {
          ...base,
          kind,
          request: {
            parent_client_order_id: root.client_order_id,
            target_movement: movement,
            target_movement_type: this.#state.draft.targetMovementType,
          },
        };
        break;
      }
      case "replacement": {
        const limitText = this.#state.draft.replacementLimit.trim();
        const limit = Number(limitText);
        if (limitText === "" || !Number.isInteger(limit) || limit < 0) {
          this.#setValidationError(
            "Replacement limit must be a non-negative whole number.",
          );
          return;
        }
        review = {
          ...base,
          kind,
          request: {
            parent_client_order_id: root.client_order_id,
            max_order_replacements: limit,
          },
        };
        break;
      }
      case "price": {
        const threshold = Number(this.#state.draft.priceThreshold);
        if (!Number.isFinite(threshold) || threshold <= 0) {
          this.#setValidationError(
            "Price threshold must be a finite number greater than zero.",
          );
          return;
        }
        const holdText = this.#state.draft.holdDurationSeconds.trim();
        const holdDuration = holdText === "" ? null : Number(holdText);
        if (
          holdDuration !== null &&
          (!Number.isInteger(holdDuration) || holdDuration < 0)
        ) {
          this.#setValidationError(
            "Hold duration must be blank or a non-negative whole number of seconds.",
          );
          return;
        }
        review = {
          ...base,
          kind,
          request: {
            client_order_id: root.client_order_id,
            price_threshold: threshold,
            hold_duration_seconds: holdDuration,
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
    this.#state = {
      ...this.#state,
      phase: "idle",
      draft: draftForRoot(this.#state.context.rootOrder),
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
    const root = this.#state.context.rootOrder;
    if (
      root?.client_order_id !== review.target.clientOrderId ||
      maintenanceFingerprint(root) !== review.fingerprint
    ) {
      this.#state = {
        ...this.#state,
        phase: "idle",
        draft: draftForRoot(root ?? null),
        review: null,
        outcome: null,
        validationError:
          "Authoritative root strategy evidence changed before submission. Review the edit again.",
      };
      this.#emit();
      return;
    }

    const gate = buildStrategyMaintenanceAvailability(this.#state.context)[
      review.kind
    ];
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
    review: StrategyMaintenanceReview,
  ): Promise<StrategyMaintenanceOutcome> {
    switch (review.kind) {
      case "target": {
        const result = await this.#gateway.updateStrategyTarget(review.request);
        return {
          kind: "succeeded",
          title: "Future target movement updated",
          detail:
            "The root strategy accepted the new future-planning target. Existing execution evidence was not rewritten.",
          evidence: [
            { label: "Root client ID", value: result.parent_client_order_id },
            { label: "Target movement", value: String(result.target_movement) },
            { label: "Movement type", value: result.target_movement_type },
          ],
          retryExactReview: false,
        };
      }
      case "replacement": {
        const result = await this.#gateway.updateStrategyReplacementLimit(
          review.request,
        );
        return {
          kind: "succeeded",
          title: "Future replacement ceiling updated",
          detail:
            "The root strategy accepted the new ceiling without resetting its consumed replacement count.",
          evidence: [
            { label: "Root client ID", value: result.parent_client_order_id },
            {
              label: "Maximum replacements",
              value: String(result.max_order_replacements),
            },
          ],
          retryExactReview: false,
        };
      }
      case "price": {
        const result = await this.#gateway.updateStealthPriceCondition(
          review.request,
        );
        return {
          kind: "succeeded",
          title: "Price reveal condition updated",
          detail:
            "The root condition and eligible family materializations were updated atomically by the strategy owner.",
          evidence: [
            { label: "Root client ID", value: result.client_order_id },
            { label: "Price threshold", value: String(result.price_threshold) },
            {
              label: "Hold seconds",
              value:
                result.hold_duration_seconds === null
                  ? "None"
                  : String(result.hold_duration_seconds),
            },
            {
              label: "Affected conditions",
              value: String(Object.keys(result.affected_conditions).length),
            },
          ],
          retryExactReview: false,
        };
      }
    }
  }

  #stateForError(error: unknown): StrategyMaintenanceState {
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
          detail: `${error.message} Do not retry. Inspect the authoritative root projection first.`,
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
          title: "Server rejected the strategy edit",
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
        detail: `${detail}. The client cannot prove whether the edit completed. Do not retry until the projection resolves it.`,
        evidence: emptyEvidence(),
        retryExactReview: false,
      },
    };
  }

  #setValidationError(detail: string): void {
    this.#state = {
      ...this.#state,
      phase: "idle",
      review: null,
      outcome: null,
      validationError: detail,
    };
    this.#emit();
  }

  #emit(): void {
    for (const listener of this.#listeners) {
      listener(this.#state);
    }
  }
}
