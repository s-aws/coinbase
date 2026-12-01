import type {
  AnchorRepricingPolicy,
  CreateOrderParams,
  CreateSpanParams,
  Direction,
  FollowUpRevealDirection,
  OrderSide,
  RevealCondition,
  RevealPricingPolicy,
  SizingStrategy,
  StealthCreateResult,
  StealthCreateSpanResult,
  StealthPlanSpanResult,
  StealthSpanCreationMode,
  StealthSpanPlan,
  StealthSpanSizeDistribution,
  TargetMovementType,
} from "./protocol/generated/operator-api";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export type ComposerMode = "single" | "span";
export type ComposerRevealType = "price" | "time_delay" | "spread";
export type ComposerSizingType = "fixed" | "tranche";
export type ComposerPhase =
  | "editing"
  | "planning"
  | "reviewed"
  | "submitting"
  | "result";

export interface StrategyComposerDraft {
  readonly mode: ComposerMode;
  readonly productId: string;
  readonly side: OrderSide;
  readonly totalSize: string;
  readonly singleLimitPrice: string;
  readonly spanStartPrice: string;
  readonly spanPriceStep: string;
  readonly spanOrderCount: string;
  readonly spanSizeDistribution: StealthSpanSizeDistribution;
  readonly spanCreationMode: StealthSpanCreationMode;
  readonly revealType: ComposerRevealType;
  readonly priceThreshold: string;
  readonly priceDirection: Direction;
  readonly holdDurationSeconds: string;
  readonly delaySeconds: string;
  readonly jitterSeconds: string;
  readonly maxSpread: string;
  readonly sizingType: ComposerSizingType;
  readonly tranches: string;
  readonly icebergMode: boolean;
  readonly revealPricingPolicy: Exclude<RevealPricingPolicy, null>;
  readonly followUpRevealDirection: FollowUpRevealDirection;
  readonly notes: string;
  readonly maxOrderReplacements: string;
  readonly targetMovement: string;
  readonly targetMovementType: TargetMovementType;
  readonly enableHotpointReplication: boolean;
  readonly anchorEnabled: boolean;
  readonly anchorReferencePriceSource: "last_trade" | "midpoint" | "top_of_book";
  readonly anchorDistanceType: "P" | "A";
  readonly anchorTargetDistance: string;
  readonly anchorMaxDistance: string;
  readonly anchorUpdateMode: "adaptive" | "fixed";
  readonly anchorFixedIntervalSeconds: string;
  readonly anchorAllowRevealedReprice: boolean;
  readonly anchorMinPriceChange: string;
  readonly anchorHysteresisBps: string;
  readonly anchorMinRepriceIntervalSeconds: string;
  readonly anchorMaxRepricesPerHour: string;
  readonly anchorPostOnlyRequired: boolean;
  readonly anchorConvergeToTarget: boolean;
  readonly anchorInheritToFollowUps: boolean;
  readonly anchorSlideMode: boolean;
  readonly anchorMaxStepPerReprice: string;
  readonly anchorVolatilitySensitivity: string;
  readonly anchorMaxRepriceWindowSeconds: string;
  readonly anchorRequireMinimumVolume: string;
  readonly anchorEnableSpreadMonitoring: boolean;
  readonly anchorMaxSpreadBps: string;
  readonly anchorFollowUpRetreatDistance: string;
  readonly anchorFollowUpRetreatJitter: string;
}

export interface ComposerValidationError {
  readonly field: keyof StrategyComposerDraft;
  readonly message: string;
}

export type ReviewedComposerSubmission =
  | {
      readonly mode: "single";
      readonly request: CreateOrderParams;
      readonly plan: null;
    }
  | {
      readonly mode: "span";
      readonly request: CreateSpanParams;
      readonly plan: StealthSpanPlan;
    };

export type ComposerOutcome =
  | {
      readonly kind: "succeeded";
      readonly message: string;
      readonly result: StealthCreateResult | StealthCreateSpanResult;
    }
  | {
      readonly kind: "partial";
      readonly message: string;
      readonly result: StealthCreateSpanResult;
    }
  | {
      readonly kind: "not_sent";
      readonly message: string;
    }
  | {
      readonly kind: "rejected";
      readonly message: string;
      readonly code: number;
      readonly data: unknown;
    }
  | {
      readonly kind: "unknown";
      readonly message: string;
    };

export interface ComposerEnvironment {
  readonly productIds: readonly string[];
  readonly defaultProductId: string | null;
  readonly connectionReady: boolean;
  readonly engineState: string | null;
  readonly isAdmitting: boolean;
}

export interface StrategyComposerState {
  readonly draft: StrategyComposerDraft;
  readonly phase: ComposerPhase;
  readonly environment: ComposerEnvironment;
  readonly validationErrors: readonly ComposerValidationError[];
  readonly reviewError: string | null;
  readonly review: ReviewedComposerSubmission | null;
  readonly outcome: ComposerOutcome | null;
}

export interface StrategyComposerGateway {
  planStealthSpan(params: CreateSpanParams): Promise<StealthPlanSpanResult>;
  createStealthOrder(params: CreateOrderParams): Promise<StealthCreateResult>;
  createStealthSpan(params: CreateSpanParams): Promise<StealthCreateSpanResult>;
}

export type StrategyComposerListener = (state: StrategyComposerState) => void;

interface BuildSuccess<Request> {
  readonly ok: true;
  readonly request: Request;
}

interface BuildFailure {
  readonly ok: false;
  readonly errors: readonly ComposerValidationError[];
}

type BuildResult<Request> = BuildSuccess<Request> | BuildFailure;

interface CommonComposerFields {
  readonly product_id: string;
  readonly side: OrderSide;
  readonly total_size: number;
  readonly reveal_condition: RevealCondition;
  readonly reveal_pricing_policy: Exclude<RevealPricingPolicy, null>;
  readonly sizing_strategy: SizingStrategy;
  readonly follow_up_reveal_direction: FollowUpRevealDirection;
  readonly notes: string | null;
  readonly max_order_replacements: number;
  readonly target_movement: number;
  readonly target_movement_type: TargetMovementType;
  readonly anchor_repricing_policy: AnchorRepricingPolicy;
  readonly enable_hotpoint_replication: boolean;
}

const EMPTY_ENVIRONMENT: ComposerEnvironment = {
  productIds: [],
  defaultProductId: null,
  connectionReady: false,
  engineState: null,
  isAdmitting: false,
};

const BOOLEAN_DRAFT_FIELDS = new Set<keyof StrategyComposerDraft>([
  "icebergMode",
  "enableHotpointReplication",
  "anchorEnabled",
  "anchorAllowRevealedReprice",
  "anchorPostOnlyRequired",
  "anchorConvergeToTarget",
  "anchorInheritToFollowUps",
  "anchorSlideMode",
  "anchorEnableSpreadMonitoring",
]);

function defaultUuidFactory(): string {
  return globalThis.crypto.randomUUID().toLowerCase();
}

function deepFreeze<T>(value: T): T {
  if (typeof value !== "object" || value === null || Object.isFrozen(value)) {
    return value;
  }
  for (const child of Object.values(value as Record<string, unknown>)) {
    deepFreeze(child);
  }
  return Object.freeze(value);
}

function cloneAndFreeze<T>(value: T): T {
  return deepFreeze(globalThis.structuredClone(value));
}

export function createDefaultComposerDraft(
  productId = "",
): StrategyComposerDraft {
  return {
    mode: "single",
    productId,
    side: "BUY",
    totalSize: "",
    singleLimitPrice: "",
    spanStartPrice: "",
    spanPriceStep: "",
    spanOrderCount: "3",
    spanSizeDistribution: "equal",
    spanCreationMode: "independent_parents",
    revealType: "price",
    priceThreshold: "",
    priceDirection: "below",
    holdDurationSeconds: "0",
    delaySeconds: "60",
    jitterSeconds: "0",
    maxSpread: "",
    sizingType: "fixed",
    tranches: "0.25, 0.5, 0.75, 1",
    icebergMode: true,
    revealPricingPolicy: "configured_limit",
    followUpRevealDirection: "opposite",
    notes: "",
    maxOrderReplacements: "0",
    targetMovement: "0",
    targetMovementType: "P",
    enableHotpointReplication: false,
    anchorEnabled: false,
    anchorReferencePriceSource: "midpoint",
    anchorDistanceType: "P",
    anchorTargetDistance: "0.01",
    anchorMaxDistance: "0.02",
    anchorUpdateMode: "adaptive",
    anchorFixedIntervalSeconds: "60",
    anchorAllowRevealedReprice: true,
    anchorMinPriceChange: "0.01",
    anchorHysteresisBps: "5",
    anchorMinRepriceIntervalSeconds: "30",
    anchorMaxRepricesPerHour: "20",
    anchorPostOnlyRequired: true,
    anchorConvergeToTarget: true,
    anchorInheritToFollowUps: true,
    anchorSlideMode: false,
    anchorMaxStepPerReprice: "0",
    anchorVolatilitySensitivity: "1",
    anchorMaxRepriceWindowSeconds: "600",
    anchorRequireMinimumVolume: "0",
    anchorEnableSpreadMonitoring: false,
    anchorMaxSpreadBps: "50",
    anchorFollowUpRetreatDistance: "0.0005",
    anchorFollowUpRetreatJitter: "0.5",
  };
}

function requiredNumber(
  draft: StrategyComposerDraft,
  field: keyof StrategyComposerDraft,
  label: string,
  errors: ComposerValidationError[],
  options: {
    readonly minimum: number;
    readonly exclusiveMinimum?: boolean;
    readonly integer?: boolean;
    readonly maximum?: number;
  },
): number {
  const raw = draft[field];
  const parsed = typeof raw === "string" ? Number(raw.trim()) : Number.NaN;
  const belowMinimum = options.exclusiveMinimum
    ? parsed <= options.minimum
    : parsed < options.minimum;
  if (
    !Number.isFinite(parsed) ||
    belowMinimum ||
    (options.integer === true && !Number.isInteger(parsed)) ||
    (options.maximum !== undefined && parsed > options.maximum)
  ) {
    const boundary = options.exclusiveMinimum
      ? `greater than ${options.minimum}`
      : `${options.minimum} or greater`;
    const integer = options.integer === true ? "whole number " : "number ";
    const maximum =
      options.maximum === undefined ? "" : ` and no more than ${options.maximum}`;
    errors.push({
      field,
      message: `${label} must be a finite ${integer}${boundary}${maximum}.`,
    });
    return options.minimum;
  }
  return parsed;
}

function buildRevealCondition(
  draft: StrategyComposerDraft,
  errors: ComposerValidationError[],
): RevealCondition {
  if (draft.revealType === "price") {
    return {
      type: "price",
      price_threshold: requiredNumber(
        draft,
        "priceThreshold",
        "Price threshold",
        errors,
        { minimum: 0, exclusiveMinimum: true },
      ),
      direction: draft.priceDirection,
      hold_duration_seconds: requiredNumber(
        draft,
        "holdDurationSeconds",
        "Hold duration",
        errors,
        { minimum: 0, integer: true },
      ),
    };
  }
  if (draft.revealType === "time_delay") {
    const delay = requiredNumber(
      draft,
      "delaySeconds",
      "Delay",
      errors,
      { minimum: 0, integer: true },
    );
    const jitter = requiredNumber(
      draft,
      "jitterSeconds",
      "Delay jitter",
      errors,
      { minimum: 0, integer: true },
    );
    if (jitter > delay) {
      errors.push({
        field: "jitterSeconds",
        message: "Delay jitter must not exceed the delay.",
      });
    }
    return { type: "time_delay", delay_seconds: delay, jitter_seconds: jitter };
  }
  return {
    type: "spread",
    max_spread: requiredNumber(
      draft,
      "maxSpread",
      "Maximum spread",
      errors,
      { minimum: 0, exclusiveMinimum: true },
    ),
    hold_duration_seconds: requiredNumber(
      draft,
      "holdDurationSeconds",
      "Hold duration",
      errors,
      { minimum: 0, integer: true },
    ),
  };
}

function buildSizingStrategy(
  draft: StrategyComposerDraft,
  errors: ComposerValidationError[],
): SizingStrategy {
  if (draft.mode === "span" || draft.sizingType === "fixed") {
    return { type: "fixed" };
  }
  const values = draft.tranches
    .split(",")
    .map((value) => Number(value.trim()));
  const finalValue = values.at(-1);
  const valid =
    values.length > 0 &&
    values.every((value) => Number.isFinite(value) && value > 0 && value <= 1) &&
    values.every((value, index) => {
      const previous = values[index - 1];
      return index === 0 || (previous !== undefined && value > previous);
    }) &&
    finalValue !== undefined &&
    Math.abs(finalValue - 1) <= 1e-12;
  if (!valid) {
    errors.push({
      field: "tranches",
      message:
        "Tranches must be strictly increasing cumulative fractions in (0, 1], ending at 1.",
    });
  }
  return {
    type: "tranche",
    tranches: (values.length > 0 ? values : [1]) as [number, ...number[]],
    iceberg_mode: draft.icebergMode,
  };
}

function buildAnchorPolicy(
  draft: StrategyComposerDraft,
  errors: ComposerValidationError[],
): AnchorRepricingPolicy {
  if (!draft.anchorEnabled) {
    return { enabled: false };
  }
  const targetDistance = requiredNumber(
    draft,
    "anchorTargetDistance",
    "Anchor target distance",
    errors,
    { minimum: 0, exclusiveMinimum: true },
  );
  const maxDistance = requiredNumber(
    draft,
    "anchorMaxDistance",
    "Anchor maximum distance",
    errors,
    { minimum: 0 },
  );
  if (maxDistance < targetDistance) {
    errors.push({
      field: "anchorMaxDistance",
      message: "Anchor maximum distance must be at least the target distance.",
    });
  }
  const minInterval = requiredNumber(
    draft,
    "anchorMinRepriceIntervalSeconds",
    "Minimum reprice interval",
    errors,
    { minimum: 0, integer: true },
  );
  const maxWindow = requiredNumber(
    draft,
    "anchorMaxRepriceWindowSeconds",
    "Maximum reprice window",
    errors,
    { minimum: 1, integer: true },
  );
  if (maxWindow < minInterval) {
    errors.push({
      field: "anchorMaxRepriceWindowSeconds",
      message: "Maximum reprice window must be at least the minimum interval.",
    });
  }
  return {
    enabled: true,
    reference_price_source: draft.anchorReferencePriceSource,
    distance_type: draft.anchorDistanceType,
    target_distance: targetDistance,
    max_distance: maxDistance,
    update_mode: draft.anchorUpdateMode,
    fixed_interval_seconds: requiredNumber(
      draft,
      "anchorFixedIntervalSeconds",
      "Fixed interval",
      errors,
      { minimum: 1, integer: true },
    ),
    allow_revealed_reprice: draft.anchorAllowRevealedReprice,
    min_price_change: requiredNumber(
      draft,
      "anchorMinPriceChange",
      "Minimum price change",
      errors,
      { minimum: 0 },
    ),
    hysteresis_bps: requiredNumber(
      draft,
      "anchorHysteresisBps",
      "Hysteresis",
      errors,
      { minimum: 0 },
    ),
    min_reprice_interval_seconds: minInterval,
    max_reprices_per_hour: requiredNumber(
      draft,
      "anchorMaxRepricesPerHour",
      "Maximum reprices per hour",
      errors,
      { minimum: 1, integer: true },
    ),
    post_only_required: draft.anchorPostOnlyRequired,
    converge_to_target: draft.anchorConvergeToTarget,
    inherit_to_follow_ups: draft.anchorInheritToFollowUps,
    slide_mode: draft.anchorSlideMode,
    max_step_per_reprice: requiredNumber(
      draft,
      "anchorMaxStepPerReprice",
      "Maximum step per reprice",
      errors,
      { minimum: 0 },
    ),
    volatility_sensitivity: requiredNumber(
      draft,
      "anchorVolatilitySensitivity",
      "Volatility sensitivity",
      errors,
      { minimum: 0.1, maximum: 2 },
    ),
    max_reprice_window_seconds: maxWindow,
    require_minimum_volume: requiredNumber(
      draft,
      "anchorRequireMinimumVolume",
      "Required minimum volume",
      errors,
      { minimum: 0 },
    ),
    enable_spread_monitoring: draft.anchorEnableSpreadMonitoring,
    max_spread_bps: requiredNumber(
      draft,
      "anchorMaxSpreadBps",
      "Maximum spread",
      errors,
      { minimum: 0 },
    ),
    follow_up_retreat_distance: requiredNumber(
      draft,
      "anchorFollowUpRetreatDistance",
      "Follow-up retreat distance",
      errors,
      { minimum: 0 },
    ),
    follow_up_retreat_jitter: requiredNumber(
      draft,
      "anchorFollowUpRetreatJitter",
      "Follow-up retreat jitter",
      errors,
      { minimum: 0, maximum: 1 },
    ),
  };
}

function commonRequestFields(
  draft: StrategyComposerDraft,
  errors: ComposerValidationError[],
): CommonComposerFields {
  if (draft.productId.trim() === "") {
    errors.push({ field: "productId", message: "Product is required." });
  }
  return {
    product_id: draft.productId.trim(),
    side: draft.side,
    total_size: requiredNumber(draft, "totalSize", "Total size", errors, {
      minimum: 0,
      exclusiveMinimum: true,
    }),
    reveal_condition: buildRevealCondition(draft, errors),
    reveal_pricing_policy: draft.revealPricingPolicy,
    sizing_strategy: buildSizingStrategy(draft, errors),
    follow_up_reveal_direction: draft.followUpRevealDirection,
    notes: draft.notes.trim() === "" ? null : draft.notes.trim(),
    max_order_replacements: requiredNumber(
      draft,
      "maxOrderReplacements",
      "Maximum replacements",
      errors,
      { minimum: 0, integer: true },
    ),
    target_movement: requiredNumber(
      draft,
      "targetMovement",
      "Target movement",
      errors,
      { minimum: 0 },
    ),
    target_movement_type: draft.targetMovementType,
    anchor_repricing_policy: buildAnchorPolicy(draft, errors),
    enable_hotpoint_replication: draft.enableHotpointReplication,
  };
}

export function buildSingleComposerRequest(
  draft: StrategyComposerDraft,
  clientOrderId: string,
): BuildResult<CreateOrderParams> {
  const errors: ComposerValidationError[] = [];
  const common = commonRequestFields(draft, errors);
  const request: CreateOrderParams = {
    ...common,
    client_order_id: clientOrderId,
    limit_price: requiredNumber(
      draft,
      "singleLimitPrice",
      "Limit price",
      errors,
      { minimum: 0, exclusiveMinimum: true },
    ),
  };
  return errors.length === 0 ? { ok: true, request } : { ok: false, errors };
}

export function buildSpanComposerRequest(
  draft: StrategyComposerDraft,
  spanId: string,
): BuildResult<CreateSpanParams> {
  const errors: ComposerValidationError[] = [];
  const common = commonRequestFields(draft, errors);
  const request: CreateSpanParams = {
    span_id: spanId,
    product_id: common.product_id,
    side: common.side,
    total_size: common.total_size,
    start_price: requiredNumber(
      draft,
      "spanStartPrice",
      "Start price",
      errors,
      { minimum: 0, exclusiveMinimum: true },
    ),
    price_step: requiredNumber(
      draft,
      "spanPriceStep",
      "Price step",
      errors,
      { minimum: 0 },
    ),
    order_count: requiredNumber(
      draft,
      "spanOrderCount",
      "Order count",
      errors,
      { minimum: 1, integer: true, maximum: 100 },
    ),
    size_distribution: draft.spanSizeDistribution,
    creation_mode: draft.spanCreationMode,
    reveal_condition: common.reveal_condition,
    reveal_pricing_policy: common.reveal_pricing_policy,
    sizing_strategy: { type: "fixed" },
    follow_up_reveal_direction: common.follow_up_reveal_direction,
    notes: common.notes,
    max_order_replacements: common.max_order_replacements,
    target_movement: common.target_movement,
    target_movement_type: common.target_movement_type,
    anchor_repricing_policy: common.anchor_repricing_policy,
    enable_hotpoint_replication: common.enable_hotpoint_replication,
  };
  return errors.length === 0 ? { ok: true, request } : { ok: false, errors };
}

export function composerSubmissionBlockedReason(
  state: StrategyComposerState,
): string | null {
  if (!state.environment.connectionReady) {
    return "The operator session is not ready.";
  }
  if (state.environment.engineState !== "RUNNING") {
    return "The execution engine must be RUNNING.";
  }
  if (!state.environment.isAdmitting) {
    return "The execution engine is not admitting new work.";
  }
  return null;
}

function sameEnvironment(
  left: ComposerEnvironment,
  right: ComposerEnvironment,
): boolean {
  return (
    left.defaultProductId === right.defaultProductId &&
    left.connectionReady === right.connectionReady &&
    left.engineState === right.engineState &&
    left.isAdmitting === right.isAdmitting &&
    left.productIds.length === right.productIds.length &&
    left.productIds.every((productId, index) => productId === right.productIds[index])
  );
}

function spanPlanMatchesRequest(
  plan: StealthSpanPlan,
  request: CreateSpanParams,
): boolean {
  return (
    plan.span_id === request.span_id &&
    plan.creation_mode === request.creation_mode &&
    plan.size_distribution === request.size_distribution &&
    plan.requested_count === request.order_count &&
    plan.requested_total_size === request.total_size &&
    plan.orders.length === request.order_count &&
    plan.orders.every(
      (order, index) =>
        order.index === index &&
        order.product_id === request.product_id &&
        order.side === request.side,
    )
  );
}

export class StrategyComposerController {
  readonly #gateway: StrategyComposerGateway;
  readonly #uuidFactory: () => string;
  readonly #listeners = new Set<StrategyComposerListener>();
  #state: StrategyComposerState;
  #operationSerial = 0;

  public constructor(
    gateway: StrategyComposerGateway,
    uuidFactory: () => string = defaultUuidFactory,
  ) {
    this.#gateway = gateway;
    this.#uuidFactory = uuidFactory;
    this.#state = {
      draft: createDefaultComposerDraft(),
      phase: "editing",
      environment: EMPTY_ENVIRONMENT,
      validationErrors: [],
      reviewError: null,
      review: null,
      outcome: null,
    };
  }

  public getState(): StrategyComposerState {
    return this.#state;
  }

  public subscribe(listener: StrategyComposerListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateEnvironment(environment: ComposerEnvironment): void {
    const normalized: ComposerEnvironment = {
      ...environment,
      productIds: [...environment.productIds],
    };
    if (sameEnvironment(this.#state.environment, normalized)) {
      return;
    }
    const preferredProduct =
      normalized.defaultProductId ?? normalized.productIds[0] ?? "";
    const draft =
      this.#state.draft.productId === "" && preferredProduct !== ""
        ? { ...this.#state.draft, productId: preferredProduct }
        : this.#state.draft;
    this.#setState({ ...this.#state, environment: normalized, draft });
  }

  public updateDraftField(
    field: keyof StrategyComposerDraft,
    value: string | boolean,
  ): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    const expectsBoolean = BOOLEAN_DRAFT_FIELDS.has(field);
    if (expectsBoolean !== (typeof value === "boolean")) {
      return;
    }
    this.#operationSerial += 1;
    let draft: StrategyComposerDraft = {
      ...this.#state.draft,
      [field]: value,
    };
    if (field === "mode" && value === "span") {
      draft = { ...draft, sizingType: "fixed" };
    }
    this.#setState({
      ...this.#state,
      draft,
      phase: "editing",
      validationErrors: [],
      reviewError: null,
      review: null,
      outcome: null,
    });
  }

  public async review(): Promise<void> {
    if (this.#state.phase === "submitting" || this.#state.phase === "planning") {
      return;
    }
    const requestId = this.#uuidFactory();
    const draft = this.#state.draft;
    if (draft.mode === "single") {
      const built = buildSingleComposerRequest(draft, requestId);
      if (!built.ok) {
        this.#recordValidationFailure(built.errors);
        return;
      }
      this.#setState({
        ...this.#state,
        phase: "reviewed",
        validationErrors: [],
        reviewError: null,
        review: cloneAndFreeze({
          mode: "single",
          request: built.request,
          plan: null,
        }),
        outcome: null,
      });
      return;
    }

    const built = buildSpanComposerRequest(draft, requestId);
    if (!built.ok) {
      this.#recordValidationFailure(built.errors);
      return;
    }
    if (!this.#state.environment.connectionReady) {
      this.#setState({
        ...this.#state,
        reviewError: "Connect to the operator service before planning a span.",
      });
      return;
    }
    const operation = ++this.#operationSerial;
    this.#setState({
      ...this.#state,
      phase: "planning",
      validationErrors: [],
      reviewError: null,
      review: null,
      outcome: null,
    });
    try {
      const result = await this.#gateway.planStealthSpan(built.request);
      if (operation !== this.#operationSerial) {
        return;
      }
      if (!spanPlanMatchesRequest(result.span, built.request)) {
        throw new Error("The server plan does not match the reviewed span identity.");
      }
      this.#setState({
        ...this.#state,
        phase: "reviewed",
        review: cloneAndFreeze({
          mode: "span",
          request: built.request,
          plan: result.span,
        }),
        reviewError: null,
      });
    } catch (error) {
      if (operation !== this.#operationSerial) {
        return;
      }
      this.#setState({
        ...this.#state,
        phase: "editing",
        review: null,
        reviewError:
          error instanceof Error ? error.message : "Span planning failed.",
      });
    }
  }

  public async submitReviewed(): Promise<void> {
    const review = this.#state.review;
    if (review === null || this.#state.phase === "submitting") {
      return;
    }
    const blocked = composerSubmissionBlockedReason(this.#state);
    if (blocked !== null) {
      this.#setState({
        ...this.#state,
        phase: "result",
        outcome: { kind: "not_sent", message: blocked },
      });
      return;
    }
    if (review.mode === "single") {
      await this.#submitSingle(review);
      return;
    }
    await this.#submitSpan(review);
  }

  public async resumePartialSpan(): Promise<void> {
    const review = this.#state.review;
    if (
      review?.mode !== "span" ||
      this.#state.outcome?.kind !== "partial" ||
      this.#state.phase === "submitting"
    ) {
      return;
    }
    const blocked = composerSubmissionBlockedReason(this.#state);
    if (blocked !== null) {
      this.#setState({
        ...this.#state,
        phase: "result",
        outcome: { kind: "not_sent", message: blocked },
      });
      return;
    }
    await this.#submitSpan(review);
  }

  public editReviewed(): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    this.#operationSerial += 1;
    this.#setState({
      ...this.#state,
      phase: "editing",
      validationErrors: [],
      reviewError: null,
      review: null,
      outcome: null,
    });
  }

  public startNew(): void {
    if (this.#state.phase === "submitting") {
      return;
    }
    this.#operationSerial += 1;
    const productId =
      this.#state.environment.defaultProductId ??
      this.#state.environment.productIds[0] ??
      "";
    this.#setState({
      ...this.#state,
      draft: createDefaultComposerDraft(productId),
      phase: "editing",
      validationErrors: [],
      reviewError: null,
      review: null,
      outcome: null,
    });
  }

  async #submitSingle(
    review: Extract<ReviewedComposerSubmission, { readonly mode: "single" }>,
  ): Promise<void> {
    this.#setState({ ...this.#state, phase: "submitting", outcome: null });
    try {
      const result = await this.#gateway.createStealthOrder(review.request);
      this.#setState({
        ...this.#state,
        phase: "result",
        outcome: cloneAndFreeze({
          kind: "succeeded",
          message: `Created logical order ${result.client_order_id}.`,
          result,
        }),
      });
    } catch (error) {
      this.#recordSubmissionFailure(error);
    }
  }

  async #submitSpan(
    review: Extract<ReviewedComposerSubmission, { readonly mode: "span" }>,
  ): Promise<void> {
    this.#setState({ ...this.#state, phase: "submitting", outcome: null });
    try {
      const result = await this.#gateway.createStealthSpan(review.request);
      if (result.outcome === "partial") {
        this.#setState({
          ...this.#state,
          phase: "result",
          outcome: cloneAndFreeze({
            kind: "partial",
            message:
              `Span ${result.span.span_id} is partial: ` +
              `${result.span.created_count} created, ${result.span.existing_count} existing, ` +
              `${result.span.failed_count} failed.`,
            result,
          }),
        });
        return;
      }
      this.#setState({
        ...this.#state,
        phase: "result",
        outcome: cloneAndFreeze({
          kind: "succeeded",
          message:
            `Span ${result.span.span_id} completed with ` +
            `${result.span.created_count} created and ${result.span.existing_count} existing.`,
          result,
        }),
      });
    } catch (error) {
      this.#recordSubmissionFailure(error);
    }
  }

  #recordValidationFailure(errors: readonly ComposerValidationError[]): void {
    this.#setState({
      ...this.#state,
      phase: "editing",
      validationErrors: [...errors],
      reviewError: null,
      review: null,
      outcome: null,
    });
  }

  #recordSubmissionFailure(error: unknown): void {
    let outcome: ComposerOutcome;
    if (error instanceof OperatorRequestNotSentError) {
      outcome = { kind: "not_sent", message: error.message };
    } else if (error instanceof OperatorRpcError) {
      outcome = {
        kind: "rejected",
        message: error.message,
        code: error.code,
        data: error.data,
      };
    } else if (error instanceof OperatorOutcomeUnknownError) {
      outcome = { kind: "unknown", message: error.message };
    } else {
      outcome = {
        kind: "unknown",
        message:
          error instanceof Error
            ? `The submission outcome could not be established: ${error.message}`
            : "The submission outcome could not be established.",
      };
    }
    this.#setState({ ...this.#state, phase: "result", outcome });
  }

  #setState(state: StrategyComposerState): void {
    this.#state = state;
    for (const listener of this.#listeners) {
      listener(state);
    }
  }
}
