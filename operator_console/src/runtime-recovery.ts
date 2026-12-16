import type {
  ExecutionQuarantineResolveResult,
  ExecutionQuarantineReviewResult,
  ExecutionReconciliationHealth,
  RuntimeControlResult,
  RuntimeStatus,
  StealthLifecycleDeliveryHealth,
  StealthLifecycleRequeueResult,
} from "./protocol/generated/operator-api";
import type { ParamsFor } from "./protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export type RuntimeRecoveryKind = "resume" | "requeue" | "execution";

type LifecycleQuarantine =
  StealthLifecycleDeliveryHealth["quarantines"][number];
type ExecutionQuarantine =
  ExecutionReconciliationHealth["quarantines"][number];

export interface RuntimeRecoveryGateway {
  resumeRuntime(): Promise<RuntimeControlResult>;
  requeueStealthLifecycleEvent(
    params: ParamsFor<"v1.audit.stealth_lifecycle.requeue">,
  ): Promise<StealthLifecycleRequeueResult>;
  reviewExecutionQuarantine(
    params: ParamsFor<"v1.audit.execution_quarantine.review">,
  ): Promise<ExecutionQuarantineReviewResult>;
  resolveExecutionQuarantine(
    params: ParamsFor<"v1.audit.execution_quarantine.resolve">,
  ): Promise<ExecutionQuarantineResolveResult>;
}

export interface RuntimeRecoveryContext {
  readonly connectionReady: boolean;
  readonly runtime: RuntimeStatus | null;
}

export interface RuntimeRecoveryAvailability {
  readonly enabled: boolean;
  readonly reason: string;
}

export interface RuntimeRecoveryAvailabilityMap {
  readonly resume: RuntimeRecoveryAvailability;
  readonly requeue: RuntimeRecoveryAvailability;
  readonly execution: RuntimeRecoveryAvailability;
}

export interface RuntimeResumeSnapshot {
  readonly engineState: string;
  readonly isAdmitting: boolean;
  readonly isStopping: boolean;
  readonly startupPausePending: boolean;
  readonly totalInflight: number;
  readonly lifecycleWorkerRunning: boolean;
  readonly lifecycleStorageAvailable: boolean;
  readonly lifecycleUndelivered: number;
  readonly lifecycleQuarantines: number;
  readonly executionStorageAvailable: boolean;
  readonly executionBlockingCount: number;
}

export interface LifecycleQuarantineSnapshot {
  readonly eventId: string;
  readonly clientOrderId: string;
  readonly attemptCount: number;
  readonly lastError: string | null;
  readonly quarantinedAt: string | null;
}

export interface ExecutionQuarantineSnapshot {
  readonly clientOrderId: string;
  readonly exchangeOrderId: string;
  readonly productId: string;
  readonly side: string;
  readonly parentStatus: string;
  readonly stealthStatus: string | null;
  readonly syncStatus: string;
  readonly effectStatus: string;
  readonly quarantineReason: string | null;
  readonly reviewable: boolean;
  readonly reviewBlocker: string | null;
  readonly updatedAt: string;
}

export type RuntimeRecoveryReview =
  | {
      readonly kind: "resume";
      readonly fingerprint: string;
      readonly snapshot: RuntimeResumeSnapshot;
      readonly warning: string;
    }
  | {
      readonly kind: "requeue";
      readonly fingerprint: string;
      readonly target: LifecycleQuarantineSnapshot;
      readonly request: ParamsFor<"v1.audit.stealth_lifecycle.requeue">;
      readonly warning: string;
    }
  | {
      readonly kind: "execution";
      readonly fingerprint: string;
      readonly target: ExecutionQuarantineSnapshot;
      readonly evidence: ExecutionQuarantineReviewResult;
      readonly request: ParamsFor<"v1.audit.execution_quarantine.resolve">;
      readonly warning: string;
    };

export type RuntimeRecoveryOutcomeKind =
  | "succeeded"
  | "not_sent"
  | "rejected"
  | "unknown";

export interface RuntimeRecoveryOutcome {
  readonly kind: RuntimeRecoveryOutcomeKind;
  readonly title: string;
  readonly detail: string;
  readonly evidence: readonly Readonly<{
    label: string;
    value: string;
  }>[];
  readonly retryExactReview: boolean;
}

export type RuntimeRecoveryPhase =
  | "idle"
  | "loading_review"
  | "reviewing"
  | "submitting"
  | "outcome";

export interface RuntimeRecoveryState {
  readonly phase: RuntimeRecoveryPhase;
  readonly context: RuntimeRecoveryContext;
  readonly availability: RuntimeRecoveryAvailabilityMap;
  readonly review: RuntimeRecoveryReview | null;
  readonly outcome: RuntimeRecoveryOutcome | null;
  readonly validationError: string | null;
}

type RuntimeRecoveryListener = (state: RuntimeRecoveryState) => void;

const EMPTY_CONTEXT: RuntimeRecoveryContext = {
  connectionReady: false,
  runtime: null,
};

function disabled(reason: string): RuntimeRecoveryAvailability {
  return { enabled: false, reason };
}

function enabled(reason: string): RuntimeRecoveryAvailability {
  return { enabled: true, reason };
}

export function buildRuntimeRecoveryAvailability(
  context: RuntimeRecoveryContext,
): RuntimeRecoveryAvailabilityMap {
  if (!context.connectionReady) {
    const unavailable = disabled("The operator session is not live.");
    return {
      resume: unavailable,
      requeue: unavailable,
      execution: unavailable,
    };
  }
  const runtime = context.runtime;
  if (runtime === null) {
    const unavailable = disabled(
      "An authoritative runtime projection is required.",
    );
    return {
      resume: unavailable,
      requeue: unavailable,
      execution: unavailable,
    };
  }

  let resume: RuntimeRecoveryAvailability;
  if (runtime.is_stopping || runtime.engine_state === "STOPPED") {
    resume = disabled("Resume is unavailable while the runtime is stopping.");
  } else if (runtime.engine_state !== "PAUSED") {
    resume = disabled("Resume requires the runtime to be exactly PAUSED.");
  } else if (runtime.is_admitting) {
    resume = disabled(
      "The PAUSED projection is inconsistent because admission is open.",
    );
  } else if (!runtime.execution_reconciliation.storage_available) {
    resume = disabled(
      "Execution-reconciliation storage is unavailable; resume fails closed.",
    );
  } else if (runtime.execution_reconciliation.blocking_count > 0) {
    resume = disabled(
      "Resolve all execution quarantines before opening admission.",
    );
  } else {
    resume = enabled("Review opening global execution admission.");
  }

  const lifecycle = runtime.lifecycle_delivery;
  let requeue: RuntimeRecoveryAvailability;
  if (runtime.is_stopping || runtime.engine_state === "STOPPED") {
    requeue = disabled(
      "Lifecycle recovery is unavailable while the runtime is stopping.",
    );
  } else if (!lifecycle.storage_available) {
    requeue = disabled("Durable lifecycle storage is unavailable.");
  } else if (!lifecycle.worker_running) {
    requeue = disabled("The lifecycle-delivery worker is not running.");
  } else if (lifecycle.quarantines.length === 0) {
    requeue = disabled("No bounded quarantined lifecycle events are present.");
  } else {
    requeue = enabled(
      "Review one exact quarantined event without opening trading admission.",
    );
  }

  const executionHealth = runtime.execution_reconciliation;
  let execution: RuntimeRecoveryAvailability;
  if (runtime.is_stopping || runtime.engine_state === "STOPPED") {
    execution = disabled(
      "Execution recovery is unavailable while the runtime is stopping.",
    );
  } else if (runtime.engine_state !== "PAUSED" || runtime.is_admitting) {
    execution = disabled(
      "Execution recovery requires the runtime to remain exactly PAUSED.",
    );
  } else if (!executionHealth.storage_available) {
    execution = disabled("Execution-reconciliation storage is unavailable.");
  } else if (executionHealth.quarantines.length === 0) {
    execution = disabled("No bounded execution quarantines are present.");
  } else if (!executionHealth.quarantines.some((row) => row.reviewable)) {
    execution = disabled(
      "The projected execution quarantines are not eligible for reviewed recovery.",
    );
  } else {
    execution = enabled(
      "Fetch fresh Coinbase order and fill evidence for one exact quarantine.",
    );
  }
  return { resume, requeue, execution };
}

function resumeFingerprint(runtime: RuntimeStatus): string {
  const lifecycle = runtime.lifecycle_delivery;
  return JSON.stringify({
    engine_state: runtime.engine_state,
    is_admitting: runtime.is_admitting,
    is_stopping: runtime.is_stopping,
    startup_pause_pending: runtime.startup_pause_pending,
    total_inflight: runtime.total_inflight,
    inflight: Object.entries(runtime.inflight).sort(([left], [right]) =>
      left.localeCompare(right),
    ),
    lifecycle: {
      worker_running: lifecycle.worker_running,
      storage_available: lifecycle.storage_available,
      status_counts: lifecycle.status_counts,
      total_undelivered: lifecycle.total_undelivered,
      quarantines: [...lifecycle.quarantines]
        .map((row) => quarantineSnapshot(row))
        .sort((left, right) => left.eventId.localeCompare(right.eventId)),
    },
    execution_reconciliation: {
      storage_available:
        runtime.execution_reconciliation.storage_available,
      blocking_count: runtime.execution_reconciliation.blocking_count,
      quarantines: [...runtime.execution_reconciliation.quarantines]
        .map((row) => executionQuarantineSnapshot(row))
        .sort((left, right) =>
          left.clientOrderId.localeCompare(right.clientOrderId),
        ),
    },
  });
}

function resumeSnapshot(runtime: RuntimeStatus): RuntimeResumeSnapshot {
  return {
    engineState: runtime.engine_state,
    isAdmitting: runtime.is_admitting,
    isStopping: runtime.is_stopping,
    startupPausePending: runtime.startup_pause_pending,
    totalInflight: runtime.total_inflight,
    lifecycleWorkerRunning: runtime.lifecycle_delivery.worker_running,
    lifecycleStorageAvailable: runtime.lifecycle_delivery.storage_available,
    lifecycleUndelivered: runtime.lifecycle_delivery.total_undelivered,
    lifecycleQuarantines: runtime.lifecycle_delivery.quarantines.length,
    executionStorageAvailable:
      runtime.execution_reconciliation.storage_available,
    executionBlockingCount:
      runtime.execution_reconciliation.blocking_count,
  };
}

function quarantineSnapshot(
  quarantine: LifecycleQuarantine,
): LifecycleQuarantineSnapshot {
  return {
    eventId: quarantine.event_id,
    clientOrderId: quarantine.client_order_id,
    attemptCount: quarantine.attempt_count,
    lastError: quarantine.last_error,
    quarantinedAt: quarantine.quarantined_at,
  };
}

function quarantineFingerprint(quarantine: LifecycleQuarantine): string {
  return JSON.stringify(quarantineSnapshot(quarantine));
}

function executionQuarantineSnapshot(
  quarantine: ExecutionQuarantine,
): ExecutionQuarantineSnapshot {
  return {
    clientOrderId: quarantine.client_order_id,
    exchangeOrderId: quarantine.exchange_order_id,
    productId: quarantine.product_id,
    side: quarantine.side,
    parentStatus: quarantine.parent_status,
    stealthStatus: quarantine.stealth_status,
    syncStatus: quarantine.sync_status,
    effectStatus: quarantine.effect_status,
    quarantineReason: quarantine.quarantine_reason,
    reviewable: quarantine.reviewable,
    reviewBlocker: quarantine.review_blocker,
    updatedAt: quarantine.updated_at,
  };
}

function executionQuarantineFingerprint(
  quarantine: ExecutionQuarantine,
): string {
  const snapshot = executionQuarantineSnapshot(quarantine);
  return JSON.stringify({
    clientOrderId: snapshot.clientOrderId,
    exchangeOrderId: snapshot.exchangeOrderId,
    productId: snapshot.productId,
    side: snapshot.side,
    parentStatus: snapshot.parentStatus,
    stealthStatus: snapshot.stealthStatus,
    syncStatus: snapshot.syncStatus,
    effectStatus: snapshot.effectStatus,
    quarantineReason: snapshot.quarantineReason,
    reviewable: snapshot.reviewable,
    reviewBlocker: snapshot.reviewBlocker,
  });
}

function findQuarantine(
  runtime: RuntimeStatus | null,
  eventId: string,
): LifecycleQuarantine | null {
  return (
    runtime?.lifecycle_delivery.quarantines.find(
      (quarantine) => quarantine.event_id === eventId,
    ) ?? null
  );
}

function findExecutionQuarantine(
  runtime: RuntimeStatus | null,
  clientOrderId: string,
): ExecutionQuarantine | null {
  return (
    runtime?.execution_reconciliation.quarantines.find(
      (quarantine) => quarantine.client_order_id === clientOrderId,
    ) ?? null
  );
}

function reviewMatchesContext(
  review: RuntimeRecoveryReview,
  context: RuntimeRecoveryContext,
): boolean {
  if (review.kind === "resume") {
    return (
      context.runtime !== null &&
      resumeFingerprint(context.runtime) === review.fingerprint
    );
  }
  if (review.kind === "requeue") {
    const target = findQuarantine(context.runtime, review.target.eventId);
    return (
      target !== null &&
      quarantineFingerprint(target) === review.fingerprint
    );
  }
  const target = findExecutionQuarantine(
    context.runtime,
    review.target.clientOrderId,
  );
  return (
    target !== null &&
    executionQuarantineFingerprint(target) === review.fingerprint
  );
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

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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

export class RuntimeRecoveryController {
  readonly #gateway: RuntimeRecoveryGateway;
  readonly #listeners = new Set<RuntimeRecoveryListener>();
  #state: RuntimeRecoveryState;

  public constructor(gateway: RuntimeRecoveryGateway) {
    this.#gateway = gateway;
    this.#state = {
      phase: "idle",
      context: EMPTY_CONTEXT,
      availability: buildRuntimeRecoveryAvailability(EMPTY_CONTEXT),
      review: null,
      outcome: null,
      validationError: null,
    };
  }

  public getState(): RuntimeRecoveryState {
    return this.#state;
  }

  public subscribe(listener: RuntimeRecoveryListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateContext(context: RuntimeRecoveryContext): void {
    let phase = this.#state.phase;
    let review = this.#state.review;
    let outcome = this.#state.outcome;
    let validationError = this.#state.validationError;
    if (review !== null && phase === "reviewing") {
      const stillMatches = reviewMatchesContext(review, context);
      if (!stillMatches) {
        phase = "idle";
        review = null;
        outcome = null;
        validationError =
          "Authoritative recovery evidence changed before submission. Review the action again.";
      }
    }

    this.#state = {
      ...this.#state,
      phase,
      context,
      availability: buildRuntimeRecoveryAvailability(context),
      review,
      outcome,
      validationError,
    };
    this.#emit();
  }

  public reviewResume(): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const gate = this.#state.availability.resume;
    const runtime = this.#state.context.runtime;
    if (!gate.enabled || runtime === null) {
      this.#setValidationError(gate.reason);
      return;
    }
    this.#state = {
      ...this.#state,
      phase: "reviewing",
      review: deepFreeze({
        kind: "resume",
        fingerprint: resumeFingerprint(runtime),
        snapshot: resumeSnapshot(runtime),
        warning:
          "Resume opens global execution admission. Admission-open hooks can originate exchange work immediately after the transition.",
      }),
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public reviewRequeue(eventId: string): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const gate = this.#state.availability.requeue;
    const target = findQuarantine(this.#state.context.runtime, eventId);
    if (!gate.enabled || target === null) {
      this.#setValidationError(
        target === null
          ? "The selected lifecycle quarantine is no longer projected."
          : gate.reason,
      );
      return;
    }
    this.#state = {
      ...this.#state,
      phase: "reviewing",
      review: deepFreeze({
        kind: "requeue",
        fingerprint: quarantineFingerprint(target),
        target: quarantineSnapshot(target),
        request: { event_id: target.event_id },
        warning:
          "This resets the attempt budget for one exact durable event, moves it to RETRY, and wakes its ordered delivery lane. It does not reopen trading admission.",
      }),
      outcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public async reviewExecutionQuarantine(
    clientOrderId: string,
  ): Promise<void> {
    if (
      this.#state.phase === "submitting" ||
      this.#state.phase === "loading_review"
    ) {
      return;
    }
    const gate = this.#state.availability.execution;
    const target = findExecutionQuarantine(
      this.#state.context.runtime,
      clientOrderId,
    );
    if (!gate.enabled || !target?.reviewable) {
      this.#setValidationError(
        target === null
          ? "The selected execution quarantine is no longer projected."
          : target.review_blocker ?? gate.reason,
      );
      return;
    }
    const fingerprint = executionQuarantineFingerprint(target);
    this.#state = {
      ...this.#state,
      phase: "loading_review",
      review: null,
      outcome: null,
      validationError: null,
    };
    this.#emit();

    try {
      const evidence = await this.#gateway.reviewExecutionQuarantine({
        client_order_id: target.client_order_id,
      });
      const current = findExecutionQuarantine(
        this.#state.context.runtime,
        target.client_order_id,
      );
      if (
        current === null ||
        executionQuarantineFingerprint(current) !== fingerprint
      ) {
        this.#state = {
          ...this.#state,
          phase: "idle",
          validationError:
            "Local execution evidence changed during Coinbase review. Review the action again.",
        };
      } else {
        this.#state = {
          ...this.#state,
          phase: "reviewing",
          review: deepFreeze({
            kind: "execution",
            fingerprint,
            target: executionQuarantineSnapshot(current),
            evidence,
            request: {
              client_order_id: evidence.client_order_id,
              review_digest: evidence.review_digest,
            },
            warning:
              "Confirming accepts only this price-only venue revision and queues the existing exact fill reconciler with Hotpoint automation disabled. Canonical terminal processing may still create the strategy's configured hidden follow-up; PAUSED admission prevents exchange placement until Resume. Evidence is fetched again and must match this digest.",
          }),
          outcome: null,
          validationError: null,
        };
      }
    } catch (error) {
      const detail =
        error instanceof Error ? error.message : String(error);
      this.#state = {
        ...this.#state,
        phase: "outcome",
        review: null,
        outcome: {
          kind: error instanceof OperatorRpcError ? "rejected" : "not_sent",
          title:
            error instanceof OperatorRpcError
              ? "Server rejected the evidence review"
              : "Evidence review did not complete",
          detail:
            error instanceof OperatorRpcError
              ? rpcErrorDetail(error)
              : detail,
          evidence: emptyEvidence(),
          retryExactReview: false,
        },
        validationError: null,
      };
    }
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
    if (!this.#reviewStillMatches(review)) {
      this.#state = {
        ...this.#state,
        phase: "idle",
        review: null,
        outcome: null,
        validationError:
          "Authoritative recovery evidence changed before submission. Review the action again.",
      };
      this.#emit();
      return;
    }

    const gate = buildRuntimeRecoveryAvailability(this.#state.context)[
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

  #reviewStillMatches(review: RuntimeRecoveryReview): boolean {
    return reviewMatchesContext(review, this.#state.context);
  }

  async #submit(
    review: RuntimeRecoveryReview,
  ): Promise<RuntimeRecoveryOutcome> {
    if (review.kind === "resume") {
      const result = await this.#gateway.resumeRuntime();
      return {
        kind: "succeeded",
        title: result.changed ? "Runtime resumed" : "No resume transition applied",
        detail: result.changed
          ? "The runtime confirmed RUNNING. Wait for the authoritative projection before originating another command."
          : "The runtime reported that its state did not change. Inspect the authoritative runtime projection before taking another action.",
        evidence: [
          { label: "Changed", value: result.changed ? "Yes" : "No" },
          { label: "Reported engine state", value: result.engine_state },
          {
            label: "Startup pause pending",
            value: result.startup_pause_pending ? "Yes" : "No",
          },
        ],
        retryExactReview: false,
      };
    }

    if (review.kind === "execution") {
      const result = await this.#gateway.resolveExecutionQuarantine(
        review.request,
      );
      if (
        result.client_order_id !== review.target.clientOrderId ||
        result.review_digest !== review.evidence.review_digest
      ) {
        throw new OperatorOutcomeUnknownError(
          "v1.audit.execution_quarantine.resolve",
          "the correlated response did not preserve the reviewed client identity and evidence digest",
        );
      }
      return {
        kind: "succeeded",
        title: result.changed
          ? "Execution recovery accepted"
          : "Execution recovery was already accepted",
        detail: result.changed
          ? "The reviewed venue revision committed and exact reconciliation was requested. The runtime remains PAUSED while fills and terminal effects converge; any configured hidden follow-up cannot place until Resume."
          : "No durable row changed. Inspect the execution projection for convergence before resuming.",
        evidence: [
          { label: "Logical client ID", value: result.client_order_id },
          { label: "Review digest", value: result.review_digest },
          { label: "Sync status", value: result.sync_status },
          { label: "Effect status", value: result.effect_status },
          { label: "Venue revision", value: String(result.venue_revision) },
          {
            label: "Reconciliation queued",
            value: result.reconciliation_queued ? "Yes" : "No",
          },
        ],
        retryExactReview: false,
      };
    }

    const result = await this.#gateway.requeueStealthLifecycleEvent(
      review.request,
    );
    if (
      result.event_id !== review.target.eventId ||
      result.client_order_id !== review.target.clientOrderId
    ) {
      throw new OperatorOutcomeUnknownError(
        "v1.audit.stealth_lifecycle.requeue",
        "the correlated response did not preserve the reviewed event and client identities",
      );
    }
    return {
      kind: "succeeded",
      title: result.changed
        ? "Lifecycle event requeued"
        : "Lifecycle event was already advanced",
      detail: result.changed
        ? "The exact durable event moved to RETRY and its ordered delivery lane was woken."
        : "No durable row changed. The response reports the event's current delivery status.",
      evidence: [
        { label: "Event ID", value: result.event_id },
        { label: "Logical client ID", value: result.client_order_id },
        { label: "Delivery status", value: result.delivery_status },
        { label: "Changed", value: result.changed ? "Yes" : "No" },
      ],
      retryExactReview: false,
    };
  }

  #stateForError(error: unknown): RuntimeRecoveryState {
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
          detail: `${error.message} Do not retry. Refresh and inspect the authoritative runtime and lifecycle projections first.`,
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
          title: "Server rejected the recovery command",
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
        detail: `${detail}. The client cannot prove whether the recovery command completed. Do not retry until authoritative projections resolve it.`,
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
