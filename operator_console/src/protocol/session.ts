import type {
  CreateOrderParams,
  CreateSpanParams,
  EngineState,
  ExecutionQuarantineResolveResult,
  ExecutionQuarantineReviewResult,
  RuntimeNotificationParams,
  RuntimeControlResult,
  RuntimeStatusResult,
  SessionBootstrapResult,
  SpreadNotificationParams,
  StealthCancelResult,
  StealthClearAllResult,
  StealthCreateResult,
  StealthCreateSpanResult,
  StealthExportResult,
  StealthImportResult,
  StealthLifecycleDeliveryStatus,
  StealthLifecycleRequeueResult,
  StealthMoveRevealedResult,
  StealthOrdersProjection,
  StealthPlanSpanResult,
  StealthRehideResult,
  StealthRepriceNowResult,
  StealthUpdatePriceConditionResult,
  StrategyUpdateReplacementLimitResult,
  StrategyUpdateTargetResult,
  TickerNotificationParams,
} from "./generated/operator-api";
import type {
  NotificationParamsFor,
  OperatorMethod,
  ParamsFor,
  ResultFor,
} from "./contracts";

export const OPERATOR_METHODS = {
  bootstrap: "v1.session.bootstrap",
  runtimeStatus: "v1.runtime.status",
  resumeRuntime: "v1.runtime.resume",
  requeueStealthLifecycle: "v1.audit.stealth_lifecycle.requeue",
  reviewExecutionQuarantine: "v1.audit.execution_quarantine.review",
  resolveExecutionQuarantine: "v1.audit.execution_quarantine.resolve",
  clearStealthOrders: "v1.stealth.clear_all",
  createStealthOrder: "v1.stealth.create",
  planStealthSpan: "v1.stealth.plan_span",
  createStealthSpan: "v1.stealth.create_span",
  cancelStealthOrder: "v1.stealth.cancel",
  rehideStealthOrder: "v1.stealth.rehide",
  repriceStealthOrderNow: "v1.stealth.reprice_now",
  moveRevealedStealthOrder: "v1.stealth.move_revealed",
  exportStealthOrders: "v1.stealth.export",
  importStealthOrders: "v1.stealth.import",
  updateStealthPriceCondition: "v1.stealth.update_price_condition",
  updateStrategyTarget: "v1.strategy.update_target",
  updateStrategyReplacementLimit: "v1.strategy.update_replacement_limit",
} as const satisfies Readonly<Record<string, OperatorMethod>>;

export const OPERATOR_NOTIFICATIONS = {
  runtime: "v1.projection.runtime",
  stealthOrders: "v1.projection.stealth_orders",
  ticker: "v1.market.ticker",
  spread: "v1.market.spread_snapshot",
} as const;

export type SessionConnectionPhase =
  | "connecting"
  | "bootstrapping"
  | "ready"
  | "stale"
  | "reconnecting"
  | "error"
  | "disconnected";

export interface SessionConnectionState {
  readonly phase: SessionConnectionPhase;
  readonly detail: string;
  readonly attempt: number;
  readonly lastMessageAt: number | null;
  readonly retryAt: number | null;
}

interface SocketMessageEvent {
  readonly data: unknown;
}

interface SocketCloseEvent {
  readonly code: number;
  readonly reason: string;
}

export interface OperatorSocket {
  readonly readyState: number;
  onopen: (() => void) | null;
  onmessage: ((event: SocketMessageEvent) => void) | null;
  onerror: (() => void) | null;
  onclose: ((event: SocketCloseEvent) => void) | null;
  send(data: string): void;
  close(code?: number, reason?: string): void;
}

export type SessionTimer = ReturnType<typeof setTimeout>;

export interface SessionClock {
  now(): number;
  setTimeout(callback: () => void, delayMilliseconds: number): SessionTimer;
  clearTimeout(timer: SessionTimer): void;
}

export interface SessionCallbacks {
  readonly onConnection: (state: SessionConnectionState) => void;
  readonly onMessageObserved: (observedAt: number) => void;
  readonly onBootstrap: (result: SessionBootstrapResult) => void;
  readonly onRuntimeStatus: (result: RuntimeStatusResult) => void;
  readonly onRuntimeProjection: (
    params: NotificationParamsFor<"v1.projection.runtime">,
  ) => void;
  readonly onStealthProjection: (
    params: NotificationParamsFor<"v1.projection.stealth_orders">,
  ) => void;
  readonly onTicker: (
    params: NotificationParamsFor<"v1.market.ticker">,
  ) => void;
  readonly onSpread: (
    params: NotificationParamsFor<"v1.market.spread_snapshot">,
  ) => void;
  readonly onProtocolIssue: (issue: string) => void;
}

export interface OperatorSessionOptions {
  readonly url: string;
  readonly callbacks: SessionCallbacks;
  readonly socketFactory?: (url: string) => OperatorSocket;
  readonly requestIdFactory?: () => string;
  readonly clock?: SessionClock;
  readonly requestTimeoutMilliseconds?: number;
  readonly healthPollMilliseconds?: number;
}

interface PendingRequest {
  readonly method: OperatorMethod;
  readonly resolve: (result: unknown) => void;
  readonly reject: (error: Error) => void;
  readonly timeout: SessionTimer;
  sent: boolean;
}

interface RpcErrorShape {
  readonly code: number;
  readonly message: string;
  readonly data?: unknown;
}

const SOCKET_OPEN = 1;
const DEFAULT_REQUEST_TIMEOUT_MS = 8_000;
const DEFAULT_HEALTH_POLL_MS = 10_000;
const MAX_RECONNECT_DELAY_MS = 15_000;

const defaultClock: SessionClock = {
  now: () => Date.now(),
  setTimeout: (callback, delayMilliseconds) =>
    globalThis.setTimeout(callback, delayMilliseconds),
  clearTimeout: (timer) => {
    globalThis.clearTimeout(timer);
  },
};

function defaultSocketFactory(url: string): OperatorSocket {
  return new WebSocket(url) as unknown as OperatorSocket;
}

function defaultRequestIdFactory(): string {
  return globalThis.crypto.randomUUID().toLowerCase();
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasOnlyKeys(
  value: Readonly<Record<string, unknown>>,
  allowedKeys: ReadonlySet<string>,
): boolean {
  return Object.keys(value).every((key) => allowedKeys.has(key));
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function isRpcError(value: unknown): value is RpcErrorShape {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.code === "number" &&
    Number.isInteger(value.code) &&
    typeof value.message === "string" &&
    hasOnlyKeys(value, new Set(["code", "message", "data"]))
  );
}

function isIndeterminateRpcError(error: RpcErrorShape): boolean {
  return isRecord(error.data) && error.data.reason === "indeterminate";
}

function isBootstrapResult(value: unknown): value is SessionBootstrapResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    value.protocol_version === 1 &&
    typeof value.server_time === "string" &&
    isRecord(value.capabilities) &&
    isRecord(value.runtime) &&
    isRecord(value.products) &&
    isRecord(value.stealth_orders) &&
    isRecord(value.dashboard_state)
  );
}

function isRuntimeStatusResult(value: unknown): value is RuntimeStatusResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.engine_state === "string" &&
    typeof value.is_admitting === "boolean" &&
    typeof value.is_stopping === "boolean" &&
    typeof value.total_inflight === "number" &&
    isRecord(value.lifecycle_delivery) &&
    isRecord(value.execution_reconciliation) &&
    typeof value.timestamp === "string"
  );
}

function isStealthCreateResult(value: unknown): value is StealthCreateResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.client_order_id === "string" &&
    (value.order === null || isRecord(value.order))
  );
}

function isStealthPlanSpanResult(
  value: unknown,
): value is StealthPlanSpanResult {
  if (!isRecord(value) || value.outcome !== "succeeded" || !isRecord(value.span)) {
    return false;
  }
  const span = value.span;
  return (
    typeof span.span_id === "string" &&
    typeof span.creation_mode === "string" &&
    typeof span.size_distribution === "string" &&
    typeof span.requested_count === "number" &&
    typeof span.requested_total_size === "number" &&
    typeof span.effective_total_size === "number" &&
    Array.isArray(span.orders) &&
    span.orders.length > 0 &&
    span.orders.every(
      (order) =>
        isRecord(order) &&
        typeof order.index === "number" &&
        typeof order.client_order_id === "string" &&
        typeof order.product_id === "string" &&
        typeof order.side === "string" &&
        typeof order.size === "number" &&
        typeof order.price === "number" &&
        isRecord(order.reveal_condition) &&
        isRecord(order.anchor_repricing_policy),
    )
  );
}

function isStealthCreateSpanResult(
  value: unknown,
): value is StealthCreateSpanResult {
  if (
    !isRecord(value) ||
    (value.outcome !== "succeeded" && value.outcome !== "partial") ||
    !isRecord(value.span)
  ) {
    return false;
  }
  const span = value.span;
  const statusMatchesOutcome =
    (value.outcome === "succeeded" && span.status === "success") ||
    (value.outcome === "partial" && span.status === "partial");
  return (
    statusMatchesOutcome &&
    typeof span.span_id === "string" &&
    typeof span.requested_count === "number" &&
    typeof span.created_count === "number" &&
    typeof span.existing_count === "number" &&
    typeof span.failed_count === "number" &&
    Array.isArray(span.orders)
  );
}

function isStealthCancelResult(value: unknown): value is StealthCancelResult {
  if (
    !isRecord(value) ||
    value.accepted !== true ||
    typeof value.client_order_id !== "string" ||
    typeof value.exchange_cancel_pending !== "boolean" ||
    typeof value.message !== "string" ||
    (value.order !== null && !isRecord(value.order))
  ) {
    return false;
  }
  return (
    (value.outcome === "succeeded" && !value.exchange_cancel_pending) ||
    (value.outcome === "accepted_pending" && value.exchange_cancel_pending)
  );
}

function isStealthRehideResult(value: unknown): value is StealthRehideResult {
  return (
    isRecord(value) &&
    value.outcome === "accepted_pending" &&
    value.accepted === true &&
    typeof value.client_order_id === "string" &&
    typeof value.message === "string"
  );
}

function isStealthRepriceNowResult(
  value: unknown,
): value is StealthRepriceNowResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.client_order_id === "string" &&
    typeof value.processed === "number" &&
    Number.isInteger(value.processed) &&
    value.processed >= 0
  );
}

function isStealthMoveRevealedResult(
  value: unknown,
): value is StealthMoveRevealedResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.client_order_id === "string" &&
    typeof value.old_exchange_order_id === "string" &&
    typeof value.new_placement_client_order_id === "string" &&
    (value.new_exchange_order_id === null ||
      typeof value.new_exchange_order_id === "string") &&
    typeof value.new_submitted_price === "number" &&
    Number.isFinite(value.new_submitted_price) &&
    value.new_submitted_price > 0
  );
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isStealthExportResult(value: unknown): value is StealthExportResult {
  if (
    !isRecord(value) ||
    value.outcome !== "succeeded" ||
    !isRecord(value.document)
  ) {
    return false;
  }
  const document = value.document;
  return (
    document.schema === "coinbase.stealth-orders" &&
    document.version === 2 &&
    typeof document.exported_at === "string" &&
    isNonNegativeInteger(document.count) &&
    Array.isArray(document.orders) &&
    document.orders.length === document.count &&
    document.orders.every(isRecord)
  );
}

function isImportEntryResult(value: unknown): boolean {
  if (!isRecord(value)) {
    return false;
  }
  if (
    value.succeeded === false &&
    typeof value.error === "string" &&
    hasOnlyKeys(value, new Set(["succeeded", "error"]))
  ) {
    return true;
  }
  if (
    value.succeeded === false &&
    typeof value.error === "string" &&
    "requested_client_order_id" in value &&
    "product_id" in value &&
    "side" in value &&
    hasOnlyKeys(
      value,
      new Set([
        "succeeded",
        "requested_client_order_id",
        "product_id",
        "side",
        "error",
      ]),
    )
  ) {
    return true;
  }
  return (
    typeof value.succeeded === "boolean" &&
    (value.requested_client_order_id === null ||
      typeof value.requested_client_order_id === "string") &&
    (value.client_order_id === null ||
      typeof value.client_order_id === "string") &&
    typeof value.product_id === "string" &&
    (value.side === "BUY" || value.side === "SELL") &&
    (value.error === null || typeof value.error === "string") &&
    hasOnlyKeys(
      value,
      new Set([
        "succeeded",
        "requested_client_order_id",
        "client_order_id",
        "product_id",
        "side",
        "error",
      ]),
    )
  );
}

function isStealthImportResult(value: unknown): value is StealthImportResult {
  if (
    !isRecord(value) ||
    (value.outcome !== "succeeded" && value.outcome !== "partial") ||
    !isNonNegativeInteger(value.imported) ||
    !isNonNegativeInteger(value.total) ||
    value.imported > value.total ||
    !Array.isArray(value.results) ||
    value.results.length !== value.total ||
    !value.results.every(isImportEntryResult) ||
    !Array.isArray(value.warnings) ||
    !value.warnings.every((warning) => typeof warning === "string")
  ) {
    return false;
  }
  const succeeded = value.results.filter(
    (result) => isRecord(result) && result.succeeded === true,
  ).length;
  return (
    succeeded === value.imported &&
    ((value.outcome === "succeeded" && value.imported === value.total) ||
      (value.outcome === "partial" && value.imported < value.total))
  );
}

function isStealthUpdatePriceConditionResult(
  value: unknown,
): value is StealthUpdatePriceConditionResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.client_order_id === "string" &&
    typeof value.price_threshold === "number" &&
    Number.isFinite(value.price_threshold) &&
    value.price_threshold > 0 &&
    (value.hold_duration_seconds === null ||
      isNonNegativeInteger(value.hold_duration_seconds)) &&
    isRecord(value.affected_conditions) &&
    Object.values(value.affected_conditions).every(isRecord)
  );
}

function isStrategyUpdateTargetResult(
  value: unknown,
): value is StrategyUpdateTargetResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.parent_client_order_id === "string" &&
    typeof value.target_movement === "number" &&
    Number.isFinite(value.target_movement) &&
    value.target_movement >= 0 &&
    (value.target_movement_type === "P" || value.target_movement_type === "A")
  );
}

function isStrategyUpdateReplacementLimitResult(
  value: unknown,
): value is StrategyUpdateReplacementLimitResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.parent_client_order_id === "string" &&
    isNonNegativeInteger(value.max_order_replacements)
  );
}

const ENGINE_STATES = new Set<EngineState>([
  "STARTING",
  "RUNNING",
  "PAUSING",
  "PAUSED",
  "DRAINING",
  "STOPPED",
]);

const LIFECYCLE_DELIVERY_STATUSES = new Set<StealthLifecycleDeliveryStatus>([
  "PENDING",
  "LEASED",
  "RETRY",
  "DELIVERED",
  "QUARANTINED",
]);

function isEngineState(value: unknown): value is EngineState {
  return typeof value === "string" && ENGINE_STATES.has(value as EngineState);
}

function isLifecycleDeliveryStatus(
  value: unknown,
): value is StealthLifecycleDeliveryStatus {
  return (
    typeof value === "string" &&
    LIFECYCLE_DELIVERY_STATUSES.has(value as StealthLifecycleDeliveryStatus)
  );
}

function isRuntimeControlResult(value: unknown): value is RuntimeControlResult {
  if (
    !isRecord(value) ||
    value.outcome !== "succeeded" ||
    typeof value.changed !== "boolean" ||
    !isEngineState(value.engine_state) ||
    typeof value.startup_pause_pending !== "boolean"
  ) {
    return false;
  }
  return (
    !value.changed ||
    (value.engine_state === "RUNNING" && !value.startup_pause_pending)
  );
}

function isStealthLifecycleRequeueResult(
  value: unknown,
): value is StealthLifecycleRequeueResult {
  if (
    !isRecord(value) ||
    value.outcome !== "succeeded" ||
    typeof value.event_id !== "string" ||
    (value.client_order_id !== null &&
      typeof value.client_order_id !== "string") ||
    !isLifecycleDeliveryStatus(value.delivery_status) ||
    typeof value.changed !== "boolean"
  ) {
    return false;
  }
  return !value.changed || value.delivery_status === "RETRY";
}

function isSha256(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

function isExecutionQuarantineReviewResult(
  value: unknown,
): value is ExecutionQuarantineReviewResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    typeof value.client_order_id === "string" &&
    typeof value.exchange_order_id === "string" &&
    typeof value.product_id === "string" &&
    (value.side === "BUY" || value.side === "SELL") &&
    typeof value.size === "string" &&
    typeof value.original_limit_price === "string" &&
    typeof value.revised_limit_price === "string" &&
    value.status === "FILLED" &&
    value.settled === true &&
    typeof value.filled_size === "string" &&
    typeof value.weighted_average_price === "string" &&
    typeof value.total_commission === "string" &&
    isNonNegativeInteger(value.fill_count) &&
    value.fill_count > 0 &&
    typeof value.replace_accept_timestamp === "string" &&
    isSha256(value.venue_evidence_digest) &&
    isSha256(value.fill_set_digest) &&
    isSha256(value.review_digest) &&
    typeof value.reviewed_at === "string"
  );
}

function isExecutionQuarantineResolveResult(
  value: unknown,
): value is ExecutionQuarantineResolveResult {
  return (
    isRecord(value) &&
    value.outcome === "accepted_pending" &&
    typeof value.client_order_id === "string" &&
    isSha256(value.review_digest) &&
    typeof value.changed === "boolean" &&
    typeof value.sync_status === "string" &&
    typeof value.effect_status === "string" &&
    isNonNegativeInteger(value.venue_revision) &&
    value.venue_revision > 0 &&
    typeof value.reconciliation_queued === "boolean"
  );
}

function isStealthClearAllResult(
  value: unknown,
): value is StealthClearAllResult {
  return (
    isRecord(value) &&
    value.outcome === "succeeded" &&
    isNonNegativeInteger(value.rows_deleted) &&
    isNonNegativeInteger(value.in_memory_cancelled) &&
    value.in_memory_cancel_failures === 0 &&
    typeof value.message === "string" &&
    value.message.trim() !== "" &&
    hasOnlyKeys(
      value,
      new Set([
        "outcome",
        "rows_deleted",
        "in_memory_cancelled",
        "in_memory_cancel_failures",
        "message",
      ]),
    )
  );
}

function isMutationMethod(method: OperatorMethod): boolean {
  return (
    method === OPERATOR_METHODS.resumeRuntime ||
    method === OPERATOR_METHODS.requeueStealthLifecycle ||
    method === OPERATOR_METHODS.resolveExecutionQuarantine ||
    method === OPERATOR_METHODS.clearStealthOrders ||
    method === OPERATOR_METHODS.createStealthOrder ||
    method === OPERATOR_METHODS.createStealthSpan ||
    method === OPERATOR_METHODS.cancelStealthOrder ||
    method === OPERATOR_METHODS.rehideStealthOrder ||
    method === OPERATOR_METHODS.repriceStealthOrderNow ||
    method === OPERATOR_METHODS.moveRevealedStealthOrder ||
    method === OPERATOR_METHODS.importStealthOrders ||
    method === OPERATOR_METHODS.updateStealthPriceCondition ||
    method === OPERATOR_METHODS.updateStrategyTarget ||
    method === OPERATOR_METHODS.updateStrategyReplacementLimit
  );
}

function isRuntimeNotification(
  value: unknown,
): value is RuntimeNotificationParams {
  return (
    isRecord(value) &&
    isRecord(value.state) &&
    typeof value.timestamp === "string"
  );
}

function isStealthOrdersProjection(
  value: unknown,
): value is StealthOrdersProjection {
  return (
    isRecord(value) &&
    isRecord(value.orders) &&
    isRecord(value.repricing_stats) &&
    typeof value.timestamp === "string"
  );
}

function isTickerNotification(
  value: unknown,
): value is TickerNotificationParams {
  if (
    !isRecord(value) ||
    !isRecord(value.ticker) ||
    typeof value.timestamp !== "string"
  ) {
    return false;
  }
  const ticker = value.ticker;
  return (
    typeof ticker.product_id === "string" &&
    typeof ticker.source_product_id === "string" &&
    typeof ticker.price === "number" &&
    typeof ticker.time === "number" &&
    typeof ticker.server_time_ms === "number"
  );
}

function isSpreadNotification(
  value: unknown,
): value is SpreadNotificationParams {
  return (
    isRecord(value) &&
    typeof value.timestamp === "string" &&
    Array.isArray(value.spreads) &&
    value.spreads.every(
      (spread) =>
        isRecord(spread) &&
        typeof spread.product_id === "string" &&
        typeof spread.source_product_id === "string" &&
        typeof spread.bid === "number" &&
        typeof spread.ask === "number" &&
        typeof spread.mid === "number",
    )
  );
}

export class OperatorRpcError extends Error {
  public readonly code: number;
  public readonly data: unknown;

  public constructor(error: RpcErrorShape) {
    super(error.message);
    this.name = "OperatorRpcError";
    this.code = error.code;
    this.data = error.data;
  }
}

export class OperatorRequestNotSentError extends Error {
  public readonly method: OperatorMethod;

  public constructor(method: OperatorMethod, detail: string) {
    super(`${method} was not sent: ${detail}`);
    this.name = "OperatorRequestNotSentError";
    this.method = method;
  }
}

export class OperatorOutcomeUnknownError extends Error {
  public readonly method: OperatorMethod;

  public constructor(method: OperatorMethod, detail: string) {
    super(`${method} may have reached the server, but its outcome is unknown: ${detail}`);
    this.name = "OperatorOutcomeUnknownError";
    this.method = method;
  }
}

export function buildOperatorWebSocketUrl(location: {
  readonly protocol: string;
  readonly host: string;
}): string {
  const socketProtocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${socketProtocol}//${location.host}/`;
}

export class OperatorSession {
  readonly #url: string;
  readonly #callbacks: SessionCallbacks;
  readonly #socketFactory: (url: string) => OperatorSocket;
  readonly #requestIdFactory: () => string;
  readonly #clock: SessionClock;
  readonly #requestTimeoutMilliseconds: number;
  readonly #healthPollMilliseconds: number;
  readonly #pending = new Map<string, PendingRequest>();

  #socket: OperatorSocket | null = null;
  #reconnectTimer: SessionTimer | null = null;
  #healthTimer: SessionTimer | null = null;
  #healthRequestPending = false;
  #stopped = true;
  #bootstrapped = false;
  #reconnectAttempt = 0;
  #lastMessageAt: number | null = null;

  public constructor(options: OperatorSessionOptions) {
    this.#url = options.url;
    this.#callbacks = options.callbacks;
    this.#socketFactory = options.socketFactory ?? defaultSocketFactory;
    this.#requestIdFactory =
      options.requestIdFactory ?? defaultRequestIdFactory;
    this.#clock = options.clock ?? defaultClock;
    this.#requestTimeoutMilliseconds =
      options.requestTimeoutMilliseconds ?? DEFAULT_REQUEST_TIMEOUT_MS;
    this.#healthPollMilliseconds =
      options.healthPollMilliseconds ?? DEFAULT_HEALTH_POLL_MS;
  }

  public start(): void {
    if (!this.#stopped) {
      return;
    }
    this.#stopped = false;
    this.#reconnectAttempt = 0;
    this.#connect("connecting");
  }

  public stop(): void {
    if (this.#stopped) {
      return;
    }
    this.#stopped = true;
    this.#bootstrapped = false;
    this.#cancelReconnect();
    this.#cancelHealthPoll();
    this.#rejectPending("Operator session stopped");
    const socket = this.#socket;
    this.#socket = null;
    socket?.close(1000, "Console closed");
    this.#emitConnection("disconnected", "Operator session closed", 0, null);
  }

  #emitConnection(
    phase: SessionConnectionPhase,
    detail: string,
    attempt: number,
    retryAt: number | null,
  ): void {
    this.#callbacks.onConnection({
      phase,
      detail,
      attempt,
      lastMessageAt: this.#lastMessageAt,
      retryAt,
    });
  }

  #connect(phase: "connecting" | "reconnecting"): void {
    if (this.#stopped) {
      return;
    }
    this.#cancelReconnect();
    this.#bootstrapped = false;
    this.#emitConnection(
      phase,
      phase === "connecting"
        ? "Opening the operator session"
        : `Reconnect attempt ${this.#reconnectAttempt}`,
      this.#reconnectAttempt,
      null,
    );

    let socket: OperatorSocket;
    try {
      socket = this.#socketFactory(this.#url);
    } catch (error) {
      this.#scheduleReconnect(`Connection failed: ${errorMessage(error)}`);
      return;
    }
    this.#socket = socket;
    socket.onopen = () => {
      if (this.#socket !== socket || this.#stopped) {
        return;
      }
      this.#emitConnection(
        "bootstrapping",
        "Loading authoritative runtime projections",
        this.#reconnectAttempt,
        null,
      );
      void this.#bootstrap(socket);
    };
    socket.onmessage = (event) => {
      if (this.#socket === socket && !this.#stopped) {
        this.#handleMessage(event.data);
      }
    };
    socket.onerror = () => {
      if (this.#socket === socket && !this.#stopped) {
        this.#emitConnection(
          "error",
          "The operator socket reported a transport error",
          this.#reconnectAttempt,
          null,
        );
      }
    };
    socket.onclose = (event) => {
      if (this.#socket !== socket) {
        return;
      }
      this.#socket = null;
      this.#bootstrapped = false;
      this.#cancelHealthPoll();
      this.#rejectPending(
        `Operator socket closed (${event.code})${
          event.reason === "" ? "" : `: ${event.reason}`
        }`,
      );
      if (!this.#stopped) {
        this.#scheduleReconnect(
          event.reason === ""
            ? `Connection closed with code ${event.code}`
            : event.reason,
        );
      }
    };
  }

  async #bootstrap(socket: OperatorSocket): Promise<void> {
    try {
      const result = await this.#request(OPERATOR_METHODS.bootstrap, {});
      if (this.#socket !== socket || this.#stopped) {
        return;
      }
      if (!isBootstrapResult(result)) {
        throw new Error("Bootstrap response does not match protocol version 1");
      }
      this.#bootstrapped = true;
      this.#reconnectAttempt = 0;
      this.#callbacks.onBootstrap(result);
      this.#emitConnection(
        "ready",
        "Authoritative projections are live",
        0,
        null,
      );
      this.#scheduleHealthPoll();
    } catch (error) {
      if (this.#socket !== socket || this.#stopped) {
        return;
      }
      const detail = `Bootstrap failed: ${errorMessage(error)}`;
      this.#callbacks.onProtocolIssue(detail);
      this.#emitConnection("error", detail, this.#reconnectAttempt, null);
      socket.close(1002, "Bootstrap failed");
    }
  }

  #scheduleReconnect(reason: string): void {
    if (this.#stopped || this.#reconnectTimer !== null) {
      return;
    }
    this.#reconnectAttempt += 1;
    const delay = Math.min(
      1000 * 2 ** (this.#reconnectAttempt - 1),
      MAX_RECONNECT_DELAY_MS,
    );
    const retryAt = this.#clock.now() + delay;
    this.#emitConnection(
      "reconnecting",
      `${reason}. Retrying shortly`,
      this.#reconnectAttempt,
      retryAt,
    );
    this.#reconnectTimer = this.#clock.setTimeout(() => {
      this.#reconnectTimer = null;
      this.#connect("reconnecting");
    }, delay);
  }

  #cancelReconnect(): void {
    if (this.#reconnectTimer !== null) {
      this.#clock.clearTimeout(this.#reconnectTimer);
      this.#reconnectTimer = null;
    }
  }

  #scheduleHealthPoll(): void {
    this.#cancelHealthPoll();
    if (this.#stopped || !this.#bootstrapped) {
      return;
    }
    this.#healthTimer = this.#clock.setTimeout(() => {
      this.#healthTimer = null;
      void this.#pollRuntimeHealth();
    }, this.#healthPollMilliseconds);
  }

  #cancelHealthPoll(): void {
    if (this.#healthTimer !== null) {
      this.#clock.clearTimeout(this.#healthTimer);
      this.#healthTimer = null;
    }
    this.#healthRequestPending = false;
  }

  async #pollRuntimeHealth(): Promise<void> {
    if (
      this.#stopped ||
      !this.#bootstrapped ||
      this.#healthRequestPending ||
      this.#socket?.readyState !== SOCKET_OPEN
    ) {
      this.#scheduleHealthPoll();
      return;
    }
    this.#healthRequestPending = true;
    try {
      const result = await this.#request(OPERATOR_METHODS.runtimeStatus, {});
      if (!isRuntimeStatusResult(result)) {
        throw new Error("Runtime status response violated its contract");
      }
      this.#callbacks.onRuntimeStatus(result);
      this.#emitConnection(
        "ready",
        "Authoritative projections are live",
        0,
        null,
      );
    } catch (error) {
      if (this.#shouldReportHealthFailure()) {
        this.#emitConnection(
          "stale",
          `Runtime health query failed: ${errorMessage(error)}`,
          0,
          null,
        );
      }
    } finally {
      this.#healthRequestPending = false;
      this.#scheduleHealthPoll();
    }
  }

  #shouldReportHealthFailure(): boolean {
    return !this.#stopped && this.#bootstrapped;
  }

  public async planStealthSpan(
    params: CreateSpanParams,
  ): Promise<StealthPlanSpanResult> {
    const result = await this.#request(OPERATOR_METHODS.planStealthSpan, params);
    if (!isStealthPlanSpanResult(result)) {
      const issue = "Span planning response violated its protocol contract";
      this.#protocolIssue(issue);
      throw new Error(issue);
    }
    return result;
  }

  public async resumeRuntime(): Promise<RuntimeControlResult> {
    const result = await this.#request(OPERATOR_METHODS.resumeRuntime, {});
    if (!isRuntimeControlResult(result)) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.resumeRuntime,
        "Runtime Resume response violated its protocol contract",
      );
    }
    return result;
  }

  public async requeueStealthLifecycleEvent(
    params: ParamsFor<"v1.audit.stealth_lifecycle.requeue">,
  ): Promise<StealthLifecycleRequeueResult> {
    const result = await this.#request(
      OPERATOR_METHODS.requeueStealthLifecycle,
      params,
    );
    if (
      !isStealthLifecycleRequeueResult(result) ||
      result.event_id !== params.event_id
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.requeueStealthLifecycle,
        "Lifecycle requeue response violated its protocol contract",
      );
    }
    return result;
  }

  public async reviewExecutionQuarantine(
    params: ParamsFor<"v1.audit.execution_quarantine.review">,
  ): Promise<ExecutionQuarantineReviewResult> {
    const result = await this.#request(
      OPERATOR_METHODS.reviewExecutionQuarantine,
      params,
    );
    if (
      !isExecutionQuarantineReviewResult(result) ||
      result.client_order_id !== params.client_order_id
    ) {
      const issue =
        "Execution quarantine review response violated its protocol contract";
      this.#protocolIssue(issue);
      throw new Error(issue);
    }
    return result;
  }

  public async resolveExecutionQuarantine(
    params: ParamsFor<"v1.audit.execution_quarantine.resolve">,
  ): Promise<ExecutionQuarantineResolveResult> {
    const result = await this.#request(
      OPERATOR_METHODS.resolveExecutionQuarantine,
      params,
    );
    if (
      !isExecutionQuarantineResolveResult(result) ||
      result.client_order_id !== params.client_order_id ||
      result.review_digest !== params.review_digest
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.resolveExecutionQuarantine,
        "Execution quarantine resolution response violated its protocol contract",
      );
    }
    return result;
  }

  public async clearStealthOrders(): Promise<StealthClearAllResult> {
    const result = await this.#request(OPERATOR_METHODS.clearStealthOrders, {});
    if (!isStealthClearAllResult(result)) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.clearStealthOrders,
        "Clear All response violated its protocol contract",
      );
    }
    return result;
  }

  public async createStealthOrder(
    params: CreateOrderParams,
  ): Promise<StealthCreateResult> {
    const result = await this.#request(
      OPERATOR_METHODS.createStealthOrder,
      params,
    );
    if (!isStealthCreateResult(result)) {
      const issue = "Single-order creation response violated its protocol contract";
      this.#protocolIssue(issue);
      throw new OperatorOutcomeUnknownError(
        OPERATOR_METHODS.createStealthOrder,
        issue,
      );
    }
    return result;
  }

  public async createStealthSpan(
    params: CreateSpanParams,
  ): Promise<StealthCreateSpanResult> {
    const result = await this.#request(
      OPERATOR_METHODS.createStealthSpan,
      params,
    );
    if (!isStealthCreateSpanResult(result)) {
      const issue = "Span creation response violated its protocol contract";
      this.#protocolIssue(issue);
      throw new OperatorOutcomeUnknownError(
        OPERATOR_METHODS.createStealthSpan,
        issue,
      );
    }
    return result;
  }

  public async cancelStealthOrder(
    params: ParamsFor<"v1.stealth.cancel">,
  ): Promise<StealthCancelResult> {
    const result = await this.#request(OPERATOR_METHODS.cancelStealthOrder, params);
    if (
      !isStealthCancelResult(result) ||
      result.client_order_id !== params.client_order_id
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.cancelStealthOrder,
        "Cancel response violated its protocol contract",
      );
    }
    return result;
  }

  public async rehideStealthOrder(
    params: ParamsFor<"v1.stealth.rehide">,
  ): Promise<StealthRehideResult> {
    const result = await this.#request(OPERATOR_METHODS.rehideStealthOrder, params);
    if (
      !isStealthRehideResult(result) ||
      result.client_order_id !== params.client_order_id
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.rehideStealthOrder,
        "Rehide response violated its protocol contract",
      );
    }
    return result;
  }

  public async repriceStealthOrderNow(
    params: ParamsFor<"v1.stealth.reprice_now">,
  ): Promise<StealthRepriceNowResult> {
    const result = await this.#request(
      OPERATOR_METHODS.repriceStealthOrderNow,
      params,
    );
    if (
      !isStealthRepriceNowResult(result) ||
      result.client_order_id !== params.client_order_id
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.repriceStealthOrderNow,
        "Reprice response violated its protocol contract",
      );
    }
    return result;
  }

  public async moveRevealedStealthOrder(
    params: ParamsFor<"v1.stealth.move_revealed">,
  ): Promise<StealthMoveRevealedResult> {
    const result = await this.#request(
      OPERATOR_METHODS.moveRevealedStealthOrder,
      params,
    );
    if (
      !isStealthMoveRevealedResult(result) ||
      result.client_order_id !== params.client_order_id
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.moveRevealedStealthOrder,
        "Move response violated its protocol contract",
      );
    }
    return result;
  }

  public async exportStealthOrders(): Promise<StealthExportResult> {
    const result = await this.#request(OPERATOR_METHODS.exportStealthOrders, {});
    if (!isStealthExportResult(result)) {
      const issue = "Stealth backup export response violated its protocol contract";
      this.#protocolIssue(issue);
      throw new Error(issue);
    }
    return result;
  }

  public async importStealthOrders(
    params: ParamsFor<"v1.stealth.import">,
  ): Promise<StealthImportResult> {
    const result = await this.#request(OPERATOR_METHODS.importStealthOrders, params);
    if (!isStealthImportResult(result)) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.importStealthOrders,
        "Stealth backup import response violated its protocol contract",
      );
    }
    return result;
  }

  public async updateStealthPriceCondition(
    params: ParamsFor<"v1.stealth.update_price_condition">,
  ): Promise<StealthUpdatePriceConditionResult> {
    const result = await this.#request(
      OPERATOR_METHODS.updateStealthPriceCondition,
      params,
    );
    if (
      !isStealthUpdatePriceConditionResult(result) ||
      result.client_order_id !== params.client_order_id ||
      result.price_threshold !== params.price_threshold ||
      result.hold_duration_seconds !== (params.hold_duration_seconds ?? null)
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.updateStealthPriceCondition,
        "Price-condition update response violated its protocol contract",
      );
    }
    return result;
  }

  public async updateStrategyTarget(
    params: ParamsFor<"v1.strategy.update_target">,
  ): Promise<StrategyUpdateTargetResult> {
    const result = await this.#request(OPERATOR_METHODS.updateStrategyTarget, params);
    if (
      !isStrategyUpdateTargetResult(result) ||
      result.parent_client_order_id !== params.parent_client_order_id ||
      result.target_movement !== params.target_movement ||
      result.target_movement_type !== params.target_movement_type
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.updateStrategyTarget,
        "Strategy-target update response violated its protocol contract",
      );
    }
    return result;
  }

  public async updateStrategyReplacementLimit(
    params: ParamsFor<"v1.strategy.update_replacement_limit">,
  ): Promise<StrategyUpdateReplacementLimitResult> {
    const result = await this.#request(
      OPERATOR_METHODS.updateStrategyReplacementLimit,
      params,
    );
    if (
      !isStrategyUpdateReplacementLimitResult(result) ||
      result.parent_client_order_id !== params.parent_client_order_id ||
      result.max_order_replacements !== params.max_order_replacements
    ) {
      throw this.#unknownMutationResult(
        OPERATOR_METHODS.updateStrategyReplacementLimit,
        "Replacement-limit update response violated its protocol contract",
      );
    }
    return result;
  }

  #unknownMutationResult(method: OperatorMethod, issue: string): Error {
    this.#protocolIssue(issue);
    return new OperatorOutcomeUnknownError(method, issue);
  }

  #request<Method extends OperatorMethod>(
    method: Method,
    params: ParamsFor<Method>,
  ): Promise<ResultFor<Method>> {
    const socket = this.#socket;
    if (socket?.readyState !== SOCKET_OPEN) {
      return Promise.reject(
        new OperatorRequestNotSentError(method, "operator socket is not open"),
      );
    }
    if (method !== OPERATOR_METHODS.bootstrap && !this.#bootstrapped) {
      return Promise.reject(
        new OperatorRequestNotSentError(
          method,
          "operator session is not bootstrapped",
        ),
      );
    }

    const id = this.#requestIdFactory();
    return new Promise<ResultFor<Method>>((resolve, reject) => {
      const timeout = this.#clock.setTimeout(() => {
        const pending = this.#pending.get(id);
        if (pending === undefined) {
          return;
        }
        this.#pending.delete(id);
        pending.reject(
          this.#pendingTransportError(pending, `${pending.method} timed out`),
        );
      }, this.#requestTimeoutMilliseconds);
      this.#pending.set(id, {
        method,
        resolve: (result) => {
          resolve(result as ResultFor<Method>);
        },
        reject,
        timeout,
        sent: false,
      });

      try {
        socket.send(JSON.stringify({ jsonrpc: "2.0", id, method, params }));
        const pending = this.#pending.get(id);
        if (pending !== undefined) {
          pending.sent = true;
        }
      } catch (error) {
        this.#clock.clearTimeout(timeout);
        this.#pending.delete(id);
        reject(
          new OperatorRequestNotSentError(
            method,
            error instanceof Error ? error.message : "socket send failed",
          ),
        );
      }
    });
  }

  #handleMessage(data: unknown): void {
    if (typeof data !== "string") {
      this.#protocolIssue("Operator protocol requires text JSON messages");
      return;
    }

    let message: unknown;
    try {
      message = JSON.parse(data) as unknown;
    } catch {
      this.#protocolIssue("Operator protocol received malformed JSON");
      return;
    }
    if (!isRecord(message) || message.jsonrpc !== "2.0") {
      this.#protocolIssue("Operator protocol received an invalid envelope");
      return;
    }

    const observedAt = this.#clock.now();
    this.#lastMessageAt = observedAt;
    this.#callbacks.onMessageObserved(observedAt);

    if ("id" in message) {
      this.#handleResponse(message);
      return;
    }
    this.#handleNotification(message);
  }

  #handleResponse(message: Readonly<Record<string, unknown>>): void {
    if (typeof message.id !== "string") {
      this.#protocolIssue("Operator response has no correlatable request ID");
      return;
    }
    const pending = this.#pending.get(message.id);
    if (pending === undefined) {
      this.#protocolIssue(`Operator response used unknown ID ${message.id}`);
      return;
    }

    const hasResult = "result" in message;
    const hasError = "error" in message;
    if (hasResult === hasError) {
      this.#rejectMalformedResponse(
        message.id,
        pending,
        "Operator response must contain result or error",
      );
      return;
    }
    const allowedKeys = hasResult
      ? new Set(["jsonrpc", "id", "result"])
      : new Set(["jsonrpc", "id", "error"]);
    if (!hasOnlyKeys(message, allowedKeys)) {
      this.#rejectMalformedResponse(
        message.id,
        pending,
        "Operator response contains unknown fields",
      );
      return;
    }

    this.#pending.delete(message.id);
    this.#clock.clearTimeout(pending.timeout);
    if (hasError) {
      if (!isRpcError(message.error)) {
        const issue = "Operator error response is malformed";
        pending.reject(this.#pendingTransportError(pending, issue));
        this.#protocolIssue(issue);
        return;
      }
      if (isMutationMethod(pending.method) && isIndeterminateRpcError(message.error)) {
        pending.reject(
          new OperatorOutcomeUnknownError(pending.method, message.error.message),
        );
        return;
      }
      pending.reject(new OperatorRpcError(message.error));
      return;
    }
    pending.resolve(message.result);
  }

  #handleNotification(message: Readonly<Record<string, unknown>>): void {
    if (!this.#bootstrapped) {
      this.#protocolIssue(
        "Operator notification arrived before bootstrap completed",
      );
      return;
    }
    if (
      !hasOnlyKeys(message, new Set(["jsonrpc", "method", "params"])) ||
      typeof message.method !== "string" ||
      !isRecord(message.params)
    ) {
      this.#protocolIssue("Operator notification envelope is malformed");
      return;
    }

    switch (message.method) {
      case OPERATOR_NOTIFICATIONS.runtime:
        if (!isRuntimeNotification(message.params)) {
          this.#protocolIssue("Runtime projection notification is malformed");
          return;
        }
        this.#callbacks.onRuntimeProjection(message.params);
        return;
      case OPERATOR_NOTIFICATIONS.stealthOrders:
        if (!isStealthOrdersProjection(message.params)) {
          this.#protocolIssue("Stealth-order projection notification is malformed");
          return;
        }
        this.#callbacks.onStealthProjection(message.params);
        return;
      case OPERATOR_NOTIFICATIONS.ticker:
        if (!isTickerNotification(message.params)) {
          this.#protocolIssue("Ticker notification is malformed");
          return;
        }
        this.#callbacks.onTicker(message.params);
        return;
      case OPERATOR_NOTIFICATIONS.spread:
        if (!isSpreadNotification(message.params)) {
          this.#protocolIssue("Spread notification is malformed");
          return;
        }
        this.#callbacks.onSpread(message.params);
        return;
      default:
        this.#protocolIssue(
          `Unsupported operator notification ${message.method}`,
        );
    }
  }

  #protocolIssue(issue: string): void {
    this.#callbacks.onProtocolIssue(issue);
  }

  #rejectMalformedResponse(
    id: string,
    pending: PendingRequest,
    issue: string,
  ): void {
    this.#pending.delete(id);
    this.#clock.clearTimeout(pending.timeout);
    pending.reject(this.#pendingTransportError(pending, issue));
    this.#protocolIssue(issue);
  }

  #pendingTransportError(pending: PendingRequest, detail: string): Error {
    if (!pending.sent) {
      return new OperatorRequestNotSentError(pending.method, detail);
    }
    if (isMutationMethod(pending.method)) {
      return new OperatorOutcomeUnknownError(pending.method, detail);
    }
    return new Error(detail);
  }

  #rejectPending(detail: string): void {
    for (const pending of this.#pending.values()) {
      this.#clock.clearTimeout(pending.timeout);
      pending.reject(this.#pendingTransportError(pending, detail));
    }
    this.#pending.clear();
  }
}
