import type {
  OperatorStealthOrder,
  RuntimeStatus,
  StealthClearAllResult,
  StealthOrdersProjection,
} from "./protocol/generated/operator-api";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export const CLEAR_ALL_CONFIRMATION = "CLEAR ALL";

export interface StrategyCleanupGateway {
  clearStealthOrders(): Promise<StealthClearAllResult>;
}

export interface StrategyCleanupContext {
  readonly connectionReady: boolean;
  readonly runtime: RuntimeStatus | null;
  readonly stealth: StealthOrdersProjection | null;
}

export interface StrategyCleanupAvailability {
  readonly enabled: boolean;
  readonly reason: string;
}

export interface CleanupOrderSnapshot {
  readonly clientOrderId: string;
  readonly parentClientOrderId: string | null;
  readonly productId: string;
  readonly side: string;
  readonly status: string;
  readonly totalSize: number | null;
  readonly revealedSize: number | null;
  readonly remainingSize: number | null;
  readonly executedSize: number | null;
  readonly activePlacementClientOrderId: string | null;
  readonly activeExchangeOrderId: string | null;
  readonly operatorCancelRequestedAt: string | null;
  readonly hasPendingRearm: boolean;
  readonly unresolvedExposure: boolean;
}

export interface CleanupRuntimeSnapshot {
  readonly engineState: string;
  readonly isAdmitting: boolean;
  readonly isStopping: boolean;
  readonly startupPausePending: boolean;
  readonly totalInflight: number;
  readonly inflight: readonly Readonly<{
    label: string;
    count: number;
  }>[];
}

export interface CleanupLifecycleSnapshot {
  readonly workerRunning: boolean;
  readonly storageAvailable: boolean;
  readonly totalUndelivered: number;
  readonly oldestUndeliveredAt: string | null;
  readonly lastError: string | null;
  readonly statusCounts: Readonly<{
    pending: number;
    leased: number;
    retry: number;
    delivered: number;
    quarantined: number;
  }>;
  readonly quarantines: readonly Readonly<{
    eventId: string;
    clientOrderId: string;
    attemptCount: number;
    lastError: string | null;
    quarantinedAt: string | null;
  }>[];
}

export interface StrategyCleanupReview {
  readonly fingerprint: string;
  readonly orders: readonly CleanupOrderSnapshot[];
  readonly runtime: CleanupRuntimeSnapshot;
  readonly lifecycle: CleanupLifecycleSnapshot;
  readonly rootCount: number;
  readonly childCount: number;
  readonly nonterminalCount: number;
  readonly unresolvedExposureCount: number;
  readonly warnings: readonly string[];
}

export type StrategyCleanupOutcomeKind =
  | "succeeded"
  | "not_sent"
  | "blocked"
  | "rejected"
  | "unknown";

export interface StrategyCleanupOutcome {
  readonly kind: StrategyCleanupOutcomeKind;
  readonly title: string;
  readonly detail: string;
  readonly evidence: readonly Readonly<{
    label: string;
    value: string;
  }>[];
  readonly retryExactReview: boolean;
}

export type StrategyCleanupPhase =
  | "idle"
  | "reviewing"
  | "submitting"
  | "outcome";

export interface StrategyCleanupState {
  readonly phase: StrategyCleanupPhase;
  readonly context: StrategyCleanupContext;
  readonly availability: StrategyCleanupAvailability;
  readonly review: StrategyCleanupReview | null;
  readonly confirmation: string;
  readonly outcome: StrategyCleanupOutcome | null;
  readonly validationError: string | null;
}

type StrategyCleanupListener = (state: StrategyCleanupState) => void;

const TERMINAL_STATUSES = new Set(["EXECUTED", "CANCELLED", "ERROR"]);

const EMPTY_CONTEXT: StrategyCleanupContext = {
  connectionReady: false,
  runtime: null,
  stealth: null,
};

function deepFreeze<T>(value: T): T {
  if (typeof value !== "object" || value === null || Object.isFrozen(value)) {
    return value;
  }
  for (const child of Object.values(value)) {
    deepFreeze(child);
  }
  return Object.freeze(value);
}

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

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function nonNegativeInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0
    ? value
    : null;
}

function orderSnapshot(order: OperatorStealthOrder): CleanupOrderSnapshot {
  const state = isRecord(order.anchor_repricing_state_json)
    ? order.anchor_repricing_state_json
    : {};
  const pendingRearm = recordField(state, "pending_rearm");
  const activePlacementClientOrderId = stringField(
    state,
    "active_placement_client_order_id",
  );
  const activeExchangeOrderId = stringField(
    state,
    "active_exchange_order_id",
  );
  const revealedSize = finiteNumber(order.revealed_size);
  const executedSize = finiteNumber(order.executed_size);
  return {
    clientOrderId: order.client_order_id,
    parentClientOrderId: order.parent_client_order_id ?? null,
    productId: order.product_id ?? "Unknown product",
    side: order.side ?? "Unknown side",
    status: order.status ?? "Unknown status",
    totalSize: finiteNumber(order.total_size),
    revealedSize,
    remainingSize: finiteNumber(order.remaining_size),
    executedSize,
    activePlacementClientOrderId,
    activeExchangeOrderId,
    operatorCancelRequestedAt: stringField(
      state,
      "operator_cancel_requested_at",
    ),
    hasPendingRearm: pendingRearm !== null,
    unresolvedExposure:
      activePlacementClientOrderId !== null ||
      activeExchangeOrderId !== null ||
      pendingRearm !== null ||
      (revealedSize ?? 0) > (executedSize ?? 0),
  };
}

function orderSnapshots(
  projection: StealthOrdersProjection,
): readonly CleanupOrderSnapshot[] {
  return Object.values(projection.orders)
    .map(orderSnapshot)
    .sort((left, right) => left.clientOrderId.localeCompare(right.clientOrderId));
}

function runtimeSnapshot(runtime: RuntimeStatus): CleanupRuntimeSnapshot {
  return {
    engineState: runtime.engine_state,
    isAdmitting: runtime.is_admitting,
    isStopping: runtime.is_stopping,
    startupPausePending: runtime.startup_pause_pending,
    totalInflight: runtime.total_inflight,
    inflight: Object.entries(runtime.inflight)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([label, count]) => ({ label, count })),
  };
}

function lifecycleSnapshot(runtime: RuntimeStatus): CleanupLifecycleSnapshot {
  const lifecycle = runtime.lifecycle_delivery;
  return {
    workerRunning: lifecycle.worker_running,
    storageAvailable: lifecycle.storage_available,
    totalUndelivered: lifecycle.total_undelivered,
    oldestUndeliveredAt: lifecycle.oldest_undelivered_at,
    lastError: lifecycle.last_error,
    statusCounts: {
      pending: lifecycle.status_counts.PENDING,
      leased: lifecycle.status_counts.LEASED,
      retry: lifecycle.status_counts.RETRY,
      delivered: lifecycle.status_counts.DELIVERED,
      quarantined: lifecycle.status_counts.QUARANTINED,
    },
    quarantines: [...lifecycle.quarantines]
      .map((row) => ({
        eventId: row.event_id,
        clientOrderId: row.client_order_id,
        attemptCount: row.attempt_count,
        lastError: row.last_error,
        quarantinedAt: row.quarantined_at,
      }))
      .sort((left, right) => left.eventId.localeCompare(right.eventId)),
  };
}

function cleanupFingerprint(
  runtime: RuntimeStatus,
  projection: StealthOrdersProjection,
): string {
  return JSON.stringify({
    orders: orderSnapshots(projection),
    runtime: runtimeSnapshot(runtime),
    lifecycle: lifecycleSnapshot(runtime),
  });
}

function disabled(reason: string): StrategyCleanupAvailability {
  return { enabled: false, reason };
}

export function buildStrategyCleanupAvailability(
  context: StrategyCleanupContext,
): StrategyCleanupAvailability {
  if (!context.connectionReady) {
    return disabled("The operator session is not live.");
  }
  if (context.runtime === null) {
    return disabled("An authoritative runtime projection is required.");
  }
  if (context.stealth === null) {
    return disabled("An authoritative stealth-order projection is required.");
  }
  if (context.runtime.engine_state === "STOPPED") {
    return disabled(
      "Clear All is unavailable after the runtime has fully stopped.",
    );
  }
  return {
    enabled: true,
    reason:
      "Review every projected logical order before requesting guarded cancellation and deletion.",
  };
}

function buildReview(
  runtime: RuntimeStatus,
  projection: StealthOrdersProjection,
): StrategyCleanupReview {
  const orders = orderSnapshots(projection);
  const rootCount = orders.filter(
    (order) => order.parentClientOrderId === null,
  ).length;
  return deepFreeze({
    fingerprint: cleanupFingerprint(runtime, projection),
    orders,
    runtime: runtimeSnapshot(runtime),
    lifecycle: lifecycleSnapshot(runtime),
    rootCount,
    childCount: orders.length - rootCount,
    nonterminalCount: orders.filter(
      (order) => !TERMINAL_STATUSES.has(order.status),
    ).length,
    unresolvedExposureCount: orders.filter(
      (order) => order.unresolvedExposure,
    ).length,
    warnings: [
      "Clear All stops every projected stealth strategy from automating further and requests canonical exchange cancellation before any row can be deleted.",
      "If any cancellation fails, exchange exposure remains unresolved, or lifecycle evidence is undelivered, the server deletes zero rows. Refresh and review again only after settlement.",
      "A successful cleanup removes guarded operational stealth rows and secondary reveal history while retaining durable audit and lifecycle evidence.",
      "Another operator session can change this state after review. The server remains authoritative; this console never removes rows optimistically.",
    ],
  });
}

function emptyEvidence(): readonly Readonly<{ label: string; value: string }>[] {
  return [];
}

function blockedOutcome(error: OperatorRpcError): StrategyCleanupOutcome | null {
  if (!isRecord(error.data) || error.data.cleared !== false) {
    return null;
  }
  const pending =
    typeof error.data.exchange_cancel_pending === "boolean"
      ? error.data.exchange_cancel_pending
      : null;
  const cancelled = nonNegativeInteger(error.data.in_memory_cancelled);
  const failures = nonNegativeInteger(error.data.in_memory_cancel_failures);
  const reason =
    typeof error.data.reason === "string" && error.data.reason !== ""
      ? error.data.reason
      : error.message;
  const evidence = [
    { label: "Rows deleted", value: "0" },
    {
      label: "Exchange cancellation pending",
      value: pending === null ? "Not reported" : pending ? "Yes" : "No",
    },
    {
      label: "In-memory cancellations requested",
      value: cancelled === null ? "Not reported" : String(cancelled),
    },
    {
      label: "Cancellation failures",
      value: failures === null ? "Not reported" : String(failures),
    },
    {
      label: "Server retryable",
      value: error.data.retryable === true ? "Yes" : "No",
    },
  ];
  return {
    kind: "blocked",
    title: "Clear All blocked; no rows deleted",
    detail: `${reason}. Cancellation requests may already have been issued. Refresh authoritative projections and create a new review after every cancellation settles.`,
    evidence,
    retryExactReview: false,
  };
}

export class StrategyCleanupController {
  readonly #gateway: StrategyCleanupGateway;
  readonly #listeners = new Set<StrategyCleanupListener>();
  #state: StrategyCleanupState;

  public constructor(gateway: StrategyCleanupGateway) {
    this.#gateway = gateway;
    this.#state = {
      phase: "idle",
      context: EMPTY_CONTEXT,
      availability: buildStrategyCleanupAvailability(EMPTY_CONTEXT),
      review: null,
      confirmation: "",
      outcome: null,
      validationError: null,
    };
  }

  public getState(): StrategyCleanupState {
    return this.#state;
  }

  public subscribe(listener: StrategyCleanupListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateContext(context: StrategyCleanupContext): void {
    let phase = this.#state.phase;
    let review = this.#state.review;
    let confirmation = this.#state.confirmation;
    let outcome = this.#state.outcome;
    let validationError = this.#state.validationError;
    if (review !== null && phase === "reviewing") {
      const stillMatches =
        context.runtime !== null &&
        context.stealth !== null &&
        cleanupFingerprint(context.runtime, context.stealth) ===
          review.fingerprint;
      if (!stillMatches) {
        phase = "idle";
        review = null;
        confirmation = "";
        outcome = null;
        validationError =
          "Authoritative cleanup evidence changed before submission. Review Clear All again.";
      }
    }
    this.#state = {
      ...this.#state,
      phase,
      context,
      availability: buildStrategyCleanupAvailability(context),
      review,
      confirmation,
      outcome,
      validationError,
    };
    this.#emit();
  }

  public reviewClearAll(): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const gate = this.#state.availability;
    const { runtime, stealth } = this.#state.context;
    if (!gate.enabled || runtime === null || stealth === null) {
      this.#setValidationError(gate.reason);
      return;
    }
    this.#state = {
      ...this.#state,
      phase: "reviewing",
      review: buildReview(runtime, stealth),
      confirmation: "",
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public updateConfirmation(value: string): void {
    if (this.#state.phase !== "reviewing") {
      return;
    }
    this.#state = {
      ...this.#state,
      confirmation: value,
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
      confirmation: "",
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
      review: null,
      confirmation: "",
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
    if (this.#state.confirmation !== CLEAR_ALL_CONFIRMATION) {
      this.#state = {
        ...this.#state,
        validationError: `Type ${CLEAR_ALL_CONFIRMATION} exactly before submitting.`,
      };
      this.#emit();
      return;
    }
    if (!this.#reviewStillMatches(review)) {
      this.#state = {
        ...this.#state,
        phase: "idle",
        review: null,
        confirmation: "",
        outcome: null,
        validationError:
          "Authoritative cleanup evidence changed before submission. Review Clear All again.",
      };
      this.#emit();
      return;
    }
    const gate = buildStrategyCleanupAvailability(this.#state.context);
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
      const result = await this.#gateway.clearStealthOrders();
      this.#state = {
        ...this.#state,
        phase: "outcome",
        outcome: {
          kind: "succeeded",
          title: "Clear All completed",
          detail:
            "The server confirmed guarded cleanup. Wait for the authoritative stealth projection; this console has not removed any rows optimistically.",
          evidence: [
            { label: "Rows deleted", value: String(result.rows_deleted) },
            {
              label: "In-memory cancellations",
              value: String(result.in_memory_cancelled),
            },
            {
              label: "Cancellation failures",
              value: String(result.in_memory_cancel_failures),
            },
            { label: "Server message", value: result.message },
          ],
          retryExactReview: false,
        },
      };
    } catch (error) {
      this.#state = this.#stateForError(error);
    }
    this.#emit();
  }

  #reviewStillMatches(review: StrategyCleanupReview): boolean {
    const { runtime, stealth } = this.#state.context;
    return (
      runtime !== null &&
      stealth !== null &&
      cleanupFingerprint(runtime, stealth) === review.fingerprint
    );
  }

  #stateForError(error: unknown): StrategyCleanupState {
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
          title: "Clear All outcome unknown",
          detail: `${error.message} Do not retry. Refresh and inspect exchange, stealth-order, runtime, and lifecycle evidence first.`,
          evidence: emptyEvidence(),
          retryExactReview: false,
        },
      };
    }
    if (error instanceof OperatorRpcError) {
      const blocked = blockedOutcome(error);
      return {
        ...this.#state,
        phase: "outcome",
        outcome:
          blocked ??
          ({
            kind: "rejected",
            title: "Server rejected Clear All",
            detail: error.message,
            evidence: emptyEvidence(),
            retryExactReview: false,
          } satisfies StrategyCleanupOutcome),
      };
    }
    const detail = error instanceof Error ? error.message : String(error);
    return {
      ...this.#state,
      phase: "outcome",
      outcome: {
        kind: "unknown",
        title: "Clear All outcome unknown",
        detail: `${detail}. The client cannot prove whether cleanup completed. Do not retry until authoritative evidence resolves it.`,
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
      confirmation: "",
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
