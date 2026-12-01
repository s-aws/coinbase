import { describe, expect, it, vi } from "vitest";

import type {
  CreateOrderParams,
  StealthBackupExportV2,
  StealthExportResult,
  StealthImportResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
} from "../src/protocol/session";
import {
  MAX_BACKUP_FILE_BYTES,
  StrategyBackupController,
  canExportBackup,
  canImportBackup,
  type StrategyBackupContext,
  type StrategyBackupFile,
  type StrategyBackupGateway,
} from "../src/strategy-backup";

const ROOT_ID = "20000000-0000-4000-8000-000000000001";
const SECOND_ROOT_ID = "20000000-0000-4000-8000-000000000002";

function makeOrder(clientOrderId = ROOT_ID): CreateOrderParams {
  return {
    client_order_id: clientOrderId,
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
    enable_hotpoint_replication: true,
  };
}

function makeExportDocument(
  orders: CreateOrderParams[] = [makeOrder()],
): StealthBackupExportV2 {
  return {
    schema: "coinbase.stealth-orders",
    version: 2,
    exported_at: "2026-12-01T16:00:00Z",
    count: orders.length,
    orders,
  };
}

function makeFile(
  document: unknown,
  overrides: Partial<StrategyBackupFile> = {},
): StrategyBackupFile {
  const text = JSON.stringify(document);
  return {
    name: "stealth-backup.json",
    size: text.length,
    text: () => Promise.resolve(text),
    ...overrides,
  };
}

function partialResult(): StealthImportResult {
  return {
    outcome: "partial",
    imported: 1,
    total: 2,
    results: [
      {
        succeeded: true,
        requested_client_order_id: ROOT_ID,
        client_order_id: ROOT_ID,
        product_id: "BTC-USD",
        side: "BUY",
        error: null,
      },
      {
        succeeded: false,
        requested_client_order_id: SECOND_ROOT_ID,
        client_order_id: null,
        product_id: "BTC-USD",
        side: "BUY",
        error: "duplicate root",
      },
    ],
    warnings: [],
  };
}

class Gateway implements StrategyBackupGateway {
  public exportCalls = 0;
  public readonly importCalls: ParamsFor<"v1.stealth.import">[] = [];
  public exportResult: StealthExportResult = {
    outcome: "succeeded",
    document: makeExportDocument(),
  };
  public importResult: StealthImportResult = {
    outcome: "succeeded",
    imported: 1,
    total: 1,
    results: [
      {
        succeeded: true,
        requested_client_order_id: ROOT_ID,
        client_order_id: ROOT_ID,
        product_id: "BTC-USD",
        side: "BUY",
        error: null,
      },
    ],
    warnings: [],
  };
  public importErrors: Error[] = [];

  public exportStealthOrders(): Promise<StealthExportResult> {
    this.exportCalls += 1;
    return Promise.resolve(this.exportResult);
  }

  public importStealthOrders(
    params: ParamsFor<"v1.stealth.import">,
  ): Promise<StealthImportResult> {
    this.importCalls.push(params);
    const error = this.importErrors.shift();
    if (error !== undefined) {
      return Promise.reject(error);
    }
    return Promise.resolve(this.importResult);
  }
}

function readyContext(
  overrides: Partial<StrategyBackupContext> = {},
): StrategyBackupContext {
  return {
    connectionReady: true,
    engineState: "RUNNING",
    isAdmitting: true,
    ...overrides,
  };
}

describe("strategy backup eligibility", () => {
  it("keeps read-only export live while import requires RUNNING admission", () => {
    const paused = readyContext({
      engineState: "PAUSED",
      isAdmitting: false,
    });
    expect(canExportBackup(paused)).toBe(true);
    expect(canImportBackup(paused)).toBe(false);
    expect(canImportBackup(readyContext())).toBe(true);
  });
});

describe("strategy backup controller", () => {
  it("downloads a lossless version 2 export without changing strategy state", async () => {
    const gateway = new Gateway();
    const downloader = vi.fn(() => "stealth-orders-backup.json");
    const controller = new StrategyBackupController(gateway, downloader);
    controller.updateContext(
      readyContext({ engineState: "PAUSED", isAdmitting: false }),
    );

    await controller.exportBackup();

    expect(gateway.exportCalls).toBe(1);
    expect(downloader).toHaveBeenCalledWith(gateway.exportResult.document);
    expect(controller.getState().exportStatus).toMatchObject({
      phase: "succeeded",
      fileName: "stealth-orders-backup.json",
      orderCount: 1,
    });
  });

  it("freezes the exact reviewed V2 document and reports durable partial results", async () => {
    const gateway = new Gateway();
    gateway.importResult = partialResult();
    const controller = new StrategyBackupController(gateway, () => "unused");
    controller.updateContext(readyContext());
    const document = makeExportDocument([
      makeOrder(ROOT_ID),
      makeOrder(SECOND_ROOT_ID),
    ]);

    await controller.loadFile(makeFile(document));
    expect(controller.getState()).toMatchObject({
      importPhase: "ready",
      candidate: { variant: "v2", orderCount: 2 },
    });
    controller.reviewImport();
    const review = controller.getState().review;
    expect(Object.isFrozen(review)).toBe(true);
    expect(Object.isFrozen(review?.document)).toBe(true);
    expect(Object.isFrozen(review?.document.orders)).toBe(true);

    await controller.submitImport();

    expect(gateway.importCalls).toHaveLength(1);
    expect(gateway.importCalls[0]?.document).toBe(review?.document);
    expect(controller.getState()).toMatchObject({
      importPhase: "outcome",
      importOutcome: {
        kind: "partial",
        retryExactReview: false,
        result: { imported: 1, total: 2 },
      },
    });
    await controller.submitImport();
    expect(gateway.importCalls).toHaveLength(1);
  });

  it("identifies legacy formats and makes Hotpoint loss explicit", async () => {
    const controller = new StrategyBackupController(new Gateway(), () => "unused");
    await controller.loadFile(
      makeFile({
        type: "export_active_stealth_orders_response",
        status: "success",
        count: 1,
        orders: [
          {
            stealth_order_id: ROOT_ID,
            product_id: "BTC-USD",
            side: "BUY",
          },
        ],
      }),
    );

    expect(controller.getState().candidate).toMatchObject({
      variant: "legacy",
      declaredCount: 1,
      orderCount: 1,
    });
    expect(controller.getState().candidate?.warnings.join(" ")).toContain(
      "did not preserve Hotpoint replication",
    );
  });

  it("rejects oversized, empty, and unsupported documents before review", async () => {
    const controller = new StrategyBackupController(new Gateway(), () => "unused");
    await controller.loadFile(
      makeFile({}, { size: MAX_BACKUP_FILE_BYTES + 1 }),
    );
    expect(controller.getState().validationError).toContain("5 MiB");

    await controller.loadFile(
      makeFile({
        schema: "coinbase.stealth-orders",
        version: 2,
        orders: [],
      }),
    );
    expect(controller.getState().validationError).toContain("no orders");

    await controller.loadFile(makeFile([makeOrder()]));
    expect(controller.getState().validationError).toContain(
      "supported document object",
    );
  });

  it("allows an exact retry only when the import was proven not sent", async () => {
    const gateway = new Gateway();
    gateway.importErrors.push(
      new OperatorRequestNotSentError(
        "v1.stealth.import",
        "socket closed before send",
      ),
    );
    const controller = new StrategyBackupController(gateway, () => "unused");
    controller.updateContext(readyContext());
    await controller.loadFile(makeFile(makeExportDocument()));
    controller.reviewImport();
    const reviewedDocument = controller.getState().review?.document;

    await controller.submitImport();
    expect(controller.getState()).toMatchObject({
      importPhase: "reviewing",
      importOutcome: { kind: "not_sent", retryExactReview: true },
    });

    await controller.submitImport();
    expect(gateway.importCalls).toHaveLength(2);
    expect(gateway.importCalls[0]?.document).toBe(reviewedDocument);
    expect(gateway.importCalls[1]?.document).toBe(reviewedDocument);
  });

  it("never replays an import with an unknown outcome", async () => {
    const gateway = new Gateway();
    gateway.importErrors.push(
      new OperatorOutcomeUnknownError("v1.stealth.import", "transport lost"),
    );
    const controller = new StrategyBackupController(gateway, () => "unused");
    controller.updateContext(readyContext());
    await controller.loadFile(makeFile(makeExportDocument()));
    controller.reviewImport();

    await controller.submitImport();
    await controller.submitImport();

    expect(gateway.importCalls).toHaveLength(1);
    expect(controller.getState()).toMatchObject({
      importPhase: "outcome",
      importOutcome: { kind: "unknown", retryExactReview: false },
    });
  });
});
