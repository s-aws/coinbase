import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  CreateOrderParams,
  CreateSpanParams,
  RuntimeNotificationParams,
  RuntimeStatusResult,
  SpreadNotificationParams,
  StealthPlanSpanResult,
  StealthOrdersProjection,
  TickerNotificationParams,
} from "../src/protocol/generated/operator-api";
import {
  buildOperatorWebSocketUrl,
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
  OperatorSession,
  type OperatorSocket,
  type SessionCallbacks,
  type SessionConnectionState,
} from "../src/protocol/session";
import {
  makeBootstrap,
  makeDashboard,
  makeRuntime,
  makeStealthProjection,
} from "./fixtures";

class FakeSocket implements OperatorSocket {
  public readyState = 0;
  public onopen: (() => void) | null = null;
  public onmessage: ((event: { readonly data: unknown }) => void) | null = null;
  public onerror: (() => void) | null = null;
  public onclose:
    | ((event: { readonly code: number; readonly reason: string }) => void)
    | null = null;
  public readonly sent: string[] = [];
  public readonly closeCalls: {
    readonly code: number | undefined;
    readonly reason: string | undefined;
  }[] = [];
  public sendError: Error | null = null;

  public send(data: string): void {
    if (this.sendError !== null) {
      throw this.sendError;
    }
    this.sent.push(data);
  }

  public close(code?: number, reason?: string): void {
    this.readyState = 3;
    this.closeCalls.push({ code, reason });
  }

  public open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  public emit(value: unknown): void {
    const data = JSON.stringify(value);
    this.onmessage?.({ data });
  }

  public serverClose(code: number, reason: string): void {
    this.readyState = 3;
    this.onclose?.({ code, reason });
  }
}

const SPAN_ID = "10000000-0000-4000-8000-000000000001";
const CLIENT_ORDER_ID = "20000000-0000-4000-8000-000000000001";

function makeSpanParams(): CreateSpanParams {
  return {
    span_id: SPAN_ID,
    product_id: "BTC-USD",
    side: "BUY",
    total_size: 0.02,
    start_price: 90_000,
    price_step: 100,
    order_count: 2,
    size_distribution: "equal",
    creation_mode: "independent_parents",
    reveal_condition: {
      type: "price",
      price_threshold: 90_000,
      direction: "below",
    },
    reveal_pricing_policy: "configured_limit",
    sizing_strategy: { type: "fixed" },
    anchor_repricing_policy: { enabled: false },
  };
}

function makeCreateOrderParams(): CreateOrderParams {
  return {
    client_order_id: CLIENT_ORDER_ID,
    product_id: "BTC-USD",
    side: "BUY",
    total_size: 0.01,
    limit_price: 90_000,
    reveal_condition: {
      type: "price",
      price_threshold: 90_000,
      direction: "below",
    },
    sizing_strategy: { type: "fixed" },
    anchor_repricing_policy: { enabled: false },
  };
}

function makePlanResult(): StealthPlanSpanResult {
  return {
    outcome: "succeeded",
    span: {
      span_id: SPAN_ID,
      creation_mode: "independent_parents",
      size_distribution: "equal",
      requested_count: 2,
      requested_total_size: 0.02,
      effective_total_size: 0.02,
      orders: [
        {
          index: 0,
          client_order_id: "30000000-0000-4000-8000-000000000001",
          parent_order_id: null,
          product_id: "BTC-USD",
          side: "BUY",
          size: 0.01,
          price: 90_000,
          reveal_condition: {
            type: "price",
            price_threshold: 90_000,
            direction: "below",
          },
          anchor_repricing_policy: { enabled: false },
        },
        {
          index: 1,
          client_order_id: "30000000-0000-4000-8000-000000000002",
          parent_order_id: null,
          product_id: "BTC-USD",
          side: "BUY",
          size: 0.01,
          price: 89_900,
          reveal_condition: {
            type: "price",
            price_threshold: 89_900,
            direction: "below",
          },
          anchor_repricing_policy: { enabled: false },
        },
      ],
    },
  };
}

interface CallbackRecords {
  readonly connections: SessionConnectionState[];
  readonly bootstraps: ReturnType<typeof makeBootstrap>[];
  readonly runtimeStatuses: RuntimeStatusResult[];
  readonly runtimeProjections: RuntimeNotificationParams[];
  readonly stealthProjections: StealthOrdersProjection[];
  readonly tickers: TickerNotificationParams[];
  readonly spreads: SpreadNotificationParams[];
  readonly protocolIssues: string[];
  readonly observedAt: number[];
}

function callbackHarness(): {
  readonly callbacks: SessionCallbacks;
  readonly records: CallbackRecords;
} {
  const records: CallbackRecords = {
    connections: [],
    bootstraps: [],
    runtimeStatuses: [],
    runtimeProjections: [],
    stealthProjections: [],
    tickers: [],
    spreads: [],
    protocolIssues: [],
    observedAt: [],
  };
  return {
    records,
    callbacks: {
      onConnection: (state) => {
        records.connections.push(state);
      },
      onMessageObserved: (observedAt) => {
        records.observedAt.push(observedAt);
      },
      onBootstrap: (result) => {
        records.bootstraps.push(result);
      },
      onRuntimeStatus: (result) => {
        records.runtimeStatuses.push(result);
      },
      onRuntimeProjection: (params) => {
        records.runtimeProjections.push(params);
      },
      onStealthProjection: (params) => {
        records.stealthProjections.push(params);
      },
      onTicker: (params) => {
        records.tickers.push(params);
      },
      onSpread: (params) => {
        records.spreads.push(params);
      },
      onProtocolIssue: (issue) => {
        records.protocolIssues.push(issue);
      },
    },
  };
}

function sequentialRequestIds(): () => string {
  let value = 0;
  return () => {
    value += 1;
    return `00000000-0000-4000-8000-${value.toString().padStart(12, "0")}`;
  };
}

function parseMessage(data: string): Readonly<Record<string, unknown>> {
  const value: unknown = JSON.parse(data);
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error("Expected a JSON object");
  }
  return value as Readonly<Record<string, unknown>>;
}

function requestId(socket: FakeSocket, index = 0): string {
  const id = parseMessage(socket.sent[index] ?? "").id;
  if (typeof id !== "string") {
    throw new Error("Expected a string request ID");
  }
  return id;
}

async function flushPromises(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}

async function bootstrapSession(
  session: OperatorSession,
  socket: FakeSocket,
): Promise<void> {
  session.start();
  socket.open();
  socket.emit({
    jsonrpc: "2.0",
    id: requestId(socket),
    result: makeBootstrap(),
  });
  await flushPromises();
}

afterEach(() => {
  vi.useRealTimers();
});

describe("operator session", () => {
  it("builds a same-origin socket URL", () => {
    expect(
      buildOperatorWebSocketUrl({ protocol: "https:", host: "console.test" }),
    ).toBe("wss://console.test/");
    expect(
      buildOperatorWebSocketUrl({ protocol: "http:", host: "localhost:8080" }),
    ).toBe("ws://localhost:8080/");
  });

  it("gates notifications on bootstrap and dispatches validated projections", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-01T10:00:00Z"));
    const sockets: FakeSocket[] = [];
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket;
      },
    });

    session.start();
    const socket = sockets[0];
    if (socket === undefined) {
      throw new Error("Expected an operator socket");
    }
    socket.open();
    expect(parseMessage(socket.sent[0] ?? "")).toMatchObject({
      jsonrpc: "2.0",
      method: "v1.session.bootstrap",
      params: {},
    });

    socket.emit({
      jsonrpc: "2.0",
      method: "v1.market.ticker",
      params: {
        ticker: {
          product_id: "BTC-USD",
          source_product_id: "BTC-USD",
          price: 95_000,
          time: 1,
          server_time_ms: 1,
        },
        timestamp: "2026-12-01T10:00:00Z",
      },
    });
    expect(records.tickers).toHaveLength(0);
    expect(records.protocolIssues.at(-1)).toContain("before bootstrap");

    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket),
      result: makeBootstrap(),
    });
    await flushPromises();

    const runtimeParams: RuntimeNotificationParams = {
      state: makeDashboard(),
      timestamp: "2026-12-01T10:01:00Z",
    };
    socket.emit({
      jsonrpc: "2.0",
      method: "v1.projection.runtime",
      params: runtimeParams,
    });
    socket.emit({
      jsonrpc: "2.0",
      method: "v1.projection.stealth_orders",
      params: makeStealthProjection(),
    });
    socket.emit({
      jsonrpc: "2.0",
      method: "v1.market.spread_snapshot",
      params: {
        spreads: [
          {
            product_id: "BTC-USD",
            source_product_id: "BTC-USD",
            bid: 94_999,
            ask: 95_001,
            mid: 95_000,
          },
        ],
        timestamp: "2026-12-01T10:01:00Z",
      },
    });

    expect(records.bootstraps).toHaveLength(1);
    expect(records.connections.at(-1)?.phase).toBe("ready");
    expect(records.runtimeProjections).toEqual([runtimeParams]);
    expect(records.stealthProjections).toHaveLength(1);
    expect(records.spreads).toHaveLength(1);
    session.stop();
  });

  it("surfaces malformed and unsupported notification variants", async () => {
    const socket = new FakeSocket();
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    session.start();
    socket.open();
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket),
      result: makeBootstrap(),
    });
    await flushPromises();

    socket.emit({
      jsonrpc: "2.0",
      method: "v1.market.ticker",
      params: { ticker: {}, timestamp: "2026-12-01T10:00:00Z" },
    });
    socket.emit({
      jsonrpc: "2.0",
      method: "v2.future.notification",
      params: {},
    });

    expect(records.protocolIssues).toEqual([
      "Ticker notification is malformed",
      "Unsupported operator notification v2.future.notification",
    ]);
    session.stop();
  });

  it("classifies commands that cannot be sent", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      socketFactory: () => socket,
    });

    await expect(
      session.createStealthOrder(makeCreateOrderParams()),
    ).rejects.toBeInstanceOf(OperatorRequestNotSentError);

    await bootstrapSession(session, socket);
    socket.sendError = new Error("write refused");
    await expect(
      session.createStealthOrder(makeCreateOrderParams()),
    ).rejects.toMatchObject({
      name: "OperatorRequestNotSentError",
      method: "v1.stealth.create",
    });
    session.stop();
  });

  it("dispatches typed span planning without mutating session state", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.planStealthSpan(makeSpanParams());
    expect(parseMessage(socket.sent[1] ?? "")).toMatchObject({
      method: "v1.stealth.plan_span",
      params: makeSpanParams(),
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: makePlanResult(),
    });

    await expect(pending).resolves.toEqual(makePlanResult());
    session.stop();
  });

  it("dispatches and validates the four Stage 5A intervention methods", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const cancel = session.cancelStealthOrder({
      client_order_id: CLIENT_ORDER_ID,
    });
    expect(parseMessage(socket.sent[1] ?? "")).toMatchObject({
      method: "v1.stealth.cancel",
      params: { client_order_id: CLIENT_ORDER_ID },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "accepted_pending",
        client_order_id: CLIENT_ORDER_ID,
        accepted: true,
        exchange_cancel_pending: true,
        order: null,
        message: "pending",
      },
    });
    await expect(cancel).resolves.toMatchObject({
      outcome: "accepted_pending",
    });

    const rehide = session.rehideStealthOrder({
      client_order_id: CLIENT_ORDER_ID,
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 2),
      result: {
        outcome: "accepted_pending",
        client_order_id: CLIENT_ORDER_ID,
        accepted: true,
        message: "pending",
      },
    });
    await expect(rehide).resolves.toMatchObject({ accepted: true });

    const reprice = session.repriceStealthOrderNow({
      client_order_id: CLIENT_ORDER_ID,
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 3),
      result: {
        outcome: "succeeded",
        client_order_id: CLIENT_ORDER_ID,
        processed: 0,
      },
    });
    await expect(reprice).resolves.toMatchObject({ processed: 0 });

    const move = session.moveRevealedStealthOrder({
      client_order_id: CLIENT_ORDER_ID,
      new_limit_price: 89_900,
      reason: "manual_user_move",
      notes: "operator review",
    });
    expect(parseMessage(socket.sent[4] ?? "")).toMatchObject({
      method: "v1.stealth.move_revealed",
      params: {
        client_order_id: CLIENT_ORDER_ID,
        new_limit_price: 89_900,
      },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 4),
      result: {
        outcome: "succeeded",
        client_order_id: CLIENT_ORDER_ID,
        old_exchange_order_id: "exchange-old",
        new_placement_client_order_id:
          "30000000-0000-4000-8000-000000000001",
        new_exchange_order_id: "exchange-new",
        new_submitted_price: 89_900,
      },
    });
    await expect(move).resolves.toMatchObject({
      new_submitted_price: 89_900,
    });
    session.stop();
  });

  it("dispatches and validates the five Stage 5B maintenance methods", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const exported = session.exportStealthOrders();
    expect(parseMessage(socket.sent[1] ?? "")).toMatchObject({
      method: "v1.stealth.export",
      params: {},
    });
    const exportDocument = {
      schema: "coinbase.stealth-orders" as const,
      version: 2 as const,
      exported_at: "2026-12-01T16:00:00Z",
      count: 1,
      orders: [makeCreateOrderParams()],
    };
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: { outcome: "succeeded", document: exportDocument },
    });
    await expect(exported).resolves.toMatchObject({ document: exportDocument });

    const imported = session.importStealthOrders({ document: exportDocument });
    expect(parseMessage(socket.sent[2] ?? "")).toMatchObject({
      method: "v1.stealth.import",
      params: { document: exportDocument },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 2),
      result: {
        outcome: "succeeded",
        imported: 1,
        total: 1,
        results: [
          {
            succeeded: true,
            requested_client_order_id: CLIENT_ORDER_ID,
            client_order_id: CLIENT_ORDER_ID,
            product_id: "BTC-USD",
            side: "BUY",
            error: null,
          },
        ],
        warnings: [],
      },
    });
    await expect(imported).resolves.toMatchObject({
      outcome: "succeeded",
      imported: 1,
    });

    const price = session.updateStealthPriceCondition({
      client_order_id: CLIENT_ORDER_ID,
      price_threshold: 90_500,
      hold_duration_seconds: null,
    });
    expect(parseMessage(socket.sent[3] ?? "")).toMatchObject({
      method: "v1.stealth.update_price_condition",
      params: {
        client_order_id: CLIENT_ORDER_ID,
        price_threshold: 90_500,
        hold_duration_seconds: null,
      },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 3),
      result: {
        outcome: "succeeded",
        client_order_id: CLIENT_ORDER_ID,
        price_threshold: 90_500,
        hold_duration_seconds: null,
        affected_conditions: { [CLIENT_ORDER_ID]: { type: "price" } },
      },
    });
    await expect(price).resolves.toMatchObject({ price_threshold: 90_500 });

    const target = session.updateStrategyTarget({
      parent_client_order_id: CLIENT_ORDER_ID,
      target_movement: 2.5,
      target_movement_type: "P",
    });
    expect(parseMessage(socket.sent[4] ?? "")).toMatchObject({
      method: "v1.strategy.update_target",
      params: {
        parent_client_order_id: CLIENT_ORDER_ID,
        target_movement: 2.5,
        target_movement_type: "P",
      },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 4),
      result: {
        outcome: "succeeded",
        parent_client_order_id: CLIENT_ORDER_ID,
        target_movement: 2.5,
        target_movement_type: "P",
      },
    });
    await expect(target).resolves.toMatchObject({ target_movement: 2.5 });

    const replacement = session.updateStrategyReplacementLimit({
      parent_client_order_id: CLIENT_ORDER_ID,
      max_order_replacements: 7,
    });
    expect(parseMessage(socket.sent[5] ?? "")).toMatchObject({
      method: "v1.strategy.update_replacement_limit",
      params: {
        parent_client_order_id: CLIENT_ORDER_ID,
        max_order_replacements: 7,
      },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 5),
      result: {
        outcome: "succeeded",
        parent_client_order_id: CLIENT_ORDER_ID,
        max_order_replacements: 7,
      },
    });
    await expect(replacement).resolves.toMatchObject({
      max_order_replacements: 7,
    });
    session.stop();
  });

  it("treats mismatched Stage 5B maintenance evidence as outcome unknown", async () => {
    const socket = new FakeSocket();
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.updateStrategyTarget({
      parent_client_order_id: CLIENT_ORDER_ID,
      target_movement: 2,
      target_movement_type: "P",
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "succeeded",
        parent_client_order_id:
          "30000000-0000-4000-8000-000000000009",
        target_movement: 2,
        target_movement_type: "P",
      },
    });

    await expect(pending).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);
    expect(records.protocolIssues).toContain(
      "Strategy-target update response violated its protocol contract",
    );
    session.stop();
  });

  it("classifies a sent Stage 5B import timeout as outcome unknown", async () => {
    vi.useFakeTimers();
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      requestTimeoutMilliseconds: 100,
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.importStealthOrders({
      document: {
        schema: "coinbase.stealth-orders",
        version: 2,
        orders: [makeCreateOrderParams()],
      },
    });
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    await vi.advanceTimersByTimeAsync(100);
    await expectation;
    session.stop();
  });

  it("treats mismatched intervention identity as an unknown outcome", async () => {
    const socket = new FakeSocket();
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.rehideStealthOrder({
      client_order_id: CLIENT_ORDER_ID,
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "accepted_pending",
        client_order_id: "30000000-0000-4000-8000-000000000009",
        accepted: true,
        message: "pending",
      },
    });

    await expect(pending).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);
    expect(records.protocolIssues).toContain(
      "Rehide response violated its protocol contract",
    );
    session.stop();
  });

  it("classifies a sent intervention timeout as outcome unknown", async () => {
    vi.useFakeTimers();
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      requestTimeoutMilliseconds: 100,
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.moveRevealedStealthOrder({
      client_order_id: CLIENT_ORDER_ID,
      new_limit_price: 89_900,
      reason: "manual_user_move",
    });
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    await vi.advanceTimersByTimeAsync(100);
    await expectation;
    session.stop();
  });

  it("treats a correlated server rejection as definitive", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.createStealthOrder(makeCreateOrderParams());
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      error: {
        code: -32602,
        message: "invalid reveal condition",
        data: { reason: "invalid_params" },
      },
    });

    await expect(pending).rejects.toBeInstanceOf(OperatorRpcError);
    await expect(pending).rejects.toMatchObject({
      code: -32602,
      message: "invalid reveal condition",
    });
    session.stop();
  });

  it("treats a correlated indeterminate mutation error as outcome unknown", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.createStealthOrder(makeCreateOrderParams());
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      error: {
        code: -32004,
        message: "result delivery could not be established",
        data: { reason: "indeterminate", retryable: false },
      },
    });

    await expect(pending).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);
    session.stop();
  });

  it("classifies a sent mutation timeout as outcome unknown", async () => {
    vi.useFakeTimers();
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      requestTimeoutMilliseconds: 100,
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.createStealthOrder(makeCreateOrderParams());
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    await vi.advanceTimersByTimeAsync(100);
    await expectation;
    session.stop();
  });

  it("never replays an outcome-unknown mutation after reconnect", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket;
      },
    });
    session.start();
    const first = sockets[0];
    if (first === undefined) {
      throw new Error("Expected the first socket");
    }
    first.open();
    first.emit({
      jsonrpc: "2.0",
      id: requestId(first),
      result: makeBootstrap(),
    });
    await flushPromises();

    const pending = session.createStealthSpan(makeSpanParams());
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    first.serverClose(1006, "transport lost");
    await expectation;
    await vi.advanceTimersByTimeAsync(1_000);

    const second = sockets[1];
    if (second === undefined) {
      throw new Error("Expected a replacement socket");
    }
    second.open();
    expect(second.sent).toHaveLength(1);
    expect(parseMessage(second.sent[0] ?? "").method).toBe(
      "v1.session.bootstrap",
    );
    session.stop();
  });

  it("reconnects with a fresh bootstrap and never replays a pending request", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      healthPollMilliseconds: 100,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => {
        const socket = new FakeSocket();
        sockets.push(socket);
        return socket;
      },
    });
    session.start();
    const first = sockets[0];
    if (first === undefined) {
      throw new Error("Expected the first socket");
    }
    first.open();
    first.emit({
      jsonrpc: "2.0",
      id: requestId(first),
      result: makeBootstrap(),
    });
    await flushPromises();
    await vi.advanceTimersByTimeAsync(100);

    expect(parseMessage(first.sent[1] ?? "").method).toBe(
      "v1.runtime.status",
    );
    first.serverClose(1006, "transport lost");
    await flushPromises();
    await vi.advanceTimersByTimeAsync(1_000);

    const second = sockets[1];
    if (second === undefined) {
      throw new Error("Expected a replacement socket");
    }
    second.open();
    expect(second.sent).toHaveLength(1);
    expect(parseMessage(second.sent[0] ?? "").method).toBe(
      "v1.session.bootstrap",
    );

    const runtimeStatus: RuntimeStatusResult = {
      outcome: "succeeded",
      ...makeRuntime(),
    };
    second.emit({
      jsonrpc: "2.0",
      id: requestId(second),
      result: makeBootstrap(),
    });
    await flushPromises();
    await vi.advanceTimersByTimeAsync(100);
    second.emit({
      jsonrpc: "2.0",
      id: requestId(second, 1),
      result: runtimeStatus,
    });
    await flushPromises();
    session.stop();
  });

  it("routes and validates Stage 5C Resume and exact lifecycle requeue", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const resume = session.resumeRuntime();
    expect(parseMessage(socket.sent[1] ?? "")).toMatchObject({
      method: "v1.runtime.resume",
      params: {},
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "succeeded",
        changed: true,
        engine_state: "RUNNING",
        startup_pause_pending: false,
      },
    });
    await expect(resume).resolves.toMatchObject({
      changed: true,
      engine_state: "RUNNING",
    });

    const eventId = "40000000-0000-4000-8000-000000000001";
    const requeue = session.requeueStealthLifecycleEvent({ event_id: eventId });
    expect(parseMessage(socket.sent[2] ?? "")).toMatchObject({
      method: "v1.audit.stealth_lifecycle.requeue",
      params: { event_id: eventId },
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 2),
      result: {
        outcome: "succeeded",
        event_id: eventId,
        client_order_id: CLIENT_ORDER_ID,
        delivery_status: "RETRY",
        changed: true,
      },
    });
    await expect(requeue).resolves.toMatchObject({
      event_id: eventId,
      delivery_status: "RETRY",
      changed: true,
    });
    session.stop();
  });

  it("classifies invalid Stage 5C success evidence as outcome unknown", async () => {
    const socket = new FakeSocket();
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const resume = session.resumeRuntime();
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "succeeded",
        changed: true,
        engine_state: "PAUSED",
        startup_pause_pending: false,
      },
    });
    await expect(resume).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);

    const eventId = "40000000-0000-4000-8000-000000000001";
    const requeue = session.requeueStealthLifecycleEvent({ event_id: eventId });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 2),
      result: {
        outcome: "succeeded",
        event_id: "40000000-0000-4000-8000-000000000009",
        client_order_id: CLIENT_ORDER_ID,
        delivery_status: "RETRY",
        changed: true,
      },
    });
    await expect(requeue).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);
    expect(records.protocolIssues).toEqual(
      expect.arrayContaining([
        "Runtime Resume response violated its protocol contract",
        "Lifecycle requeue response violated its protocol contract",
      ]),
    );
    session.stop();
  });

  it("routes and strictly validates the Stage 5D Clear All result", async () => {
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const cleanup = session.clearStealthOrders();
    expect(parseMessage(socket.sent[1] ?? "")).toMatchObject({
      method: "v1.stealth.clear_all",
      params: {},
    });
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "succeeded",
        rows_deleted: 3,
        in_memory_cancelled: 2,
        in_memory_cancel_failures: 0,
        message: "cleared",
      },
    });
    await expect(cleanup).resolves.toMatchObject({
      rows_deleted: 3,
      in_memory_cancelled: 2,
      in_memory_cancel_failures: 0,
    });
    session.stop();
  });

  it("classifies contradictory Stage 5D success evidence as outcome unknown", async () => {
    const socket = new FakeSocket();
    const { callbacks, records } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const cleanup = session.clearStealthOrders();
    socket.emit({
      jsonrpc: "2.0",
      id: requestId(socket, 1),
      result: {
        outcome: "succeeded",
        rows_deleted: 3,
        in_memory_cancelled: 2,
        in_memory_cancel_failures: 1,
        message: "cleared despite failure",
      },
    });
    await expect(cleanup).rejects.toBeInstanceOf(OperatorOutcomeUnknownError);
    expect(records.protocolIssues).toContain(
      "Clear All response violated its protocol contract",
    );
    session.stop();
  });

  it("never treats a sent Stage 5C timeout as safe to replay", async () => {
    vi.useFakeTimers();
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      requestTimeoutMilliseconds: 100,
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.resumeRuntime();
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    await vi.advanceTimersByTimeAsync(100);
    await expectation;
    session.stop();
  });

  it("never treats a sent Stage 5D Clear All timeout as safe to replay", async () => {
    vi.useFakeTimers();
    const socket = new FakeSocket();
    const { callbacks } = callbackHarness();
    const session = new OperatorSession({
      url: "ws://operator.test/",
      callbacks,
      requestIdFactory: sequentialRequestIds(),
      requestTimeoutMilliseconds: 100,
      socketFactory: () => socket,
    });
    await bootstrapSession(session, socket);

    const pending = session.clearStealthOrders();
    const expectation = expect(pending).rejects.toBeInstanceOf(
      OperatorOutcomeUnknownError,
    );
    await vi.advanceTimersByTimeAsync(100);
    await expectation;
    expect(socket.sent).toHaveLength(2);
    session.stop();
  });
});
