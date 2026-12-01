import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  RuntimeNotificationParams,
  RuntimeStatusResult,
  SpreadNotificationParams,
  StealthOrdersProjection,
  TickerNotificationParams,
} from "../src/protocol/generated/operator-api";
import {
  buildOperatorWebSocketUrl,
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

  public send(data: string): void {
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
});
