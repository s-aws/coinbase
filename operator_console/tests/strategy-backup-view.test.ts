// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from "vitest";

import type {
  CreateOrderParams,
  StealthExportResult,
  StealthImportResult,
} from "../src/protocol/generated/operator-api";
import type { ParamsFor } from "../src/protocol/contracts";
import {
  StrategyBackupController,
  type StrategyBackupFile,
  type StrategyBackupGateway,
} from "../src/strategy-backup";
import { StrategyBackupView } from "../src/strategy-backup-view";

const ROOT_ID = "20000000-0000-4000-8000-000000000001";
const SECOND_ROOT_ID = "20000000-0000-4000-8000-000000000002";

function makeOrder(clientOrderId: string): CreateOrderParams {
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
  };
}

function makeDocument() {
  const orders = [makeOrder(ROOT_ID), makeOrder(SECOND_ROOT_ID)];
  return {
    schema: "coinbase.stealth-orders" as const,
    version: 2 as const,
    exported_at: "2026-12-01T16:00:00Z",
    count: orders.length,
    orders,
  };
}

function makeFile(value: unknown): StrategyBackupFile {
  const text = JSON.stringify(value);
  return {
    name: "reviewed-backup.json",
    size: text.length,
    text: () => Promise.resolve(text),
  };
}

class ViewGateway implements StrategyBackupGateway {
  public exportCalls = 0;
  public readonly importCalls: ParamsFor<"v1.stealth.import">[] = [];

  public exportStealthOrders(): Promise<StealthExportResult> {
    this.exportCalls += 1;
    return Promise.resolve({
      outcome: "succeeded",
      document: makeDocument(),
    });
  }

  public importStealthOrders(
    params: ParamsFor<"v1.stealth.import">,
  ): Promise<StealthImportResult> {
    this.importCalls.push(params);
    return Promise.resolve({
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
      warnings: ["One entry was not created."],
    });
  }
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Missing test element ${selector}`);
  }
  return node;
}

function requiredButton(root: ParentNode, selector: string): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Missing test button ${selector}`);
  }
  return node;
}

function mount(gateway: ViewGateway) {
  const root = document.createElement("div");
  document.body.append(root);
  const controller = new StrategyBackupController(
    gateway,
    () => "stealth-orders-backup.json",
  );
  const view = new StrategyBackupView(root, {
    onExport: () => {
      void controller.exportBackup();
    },
    onFileSelected: (file) => {
      void controller.loadFile(file);
    },
    onReviewImport: () => {
      controller.reviewImport();
    },
    onSubmitImport: () => {
      void controller.submitImport();
    },
    onCancelImportReview: () => {
      controller.cancelImportReview();
    },
    onDismissImportOutcome: () => {
      controller.dismissImportOutcome();
    },
  });
  controller.subscribe((state) => {
    view.render(state);
  });
  controller.updateContext({
    connectionReady: true,
    engineState: "RUNNING",
    isAdmitting: true,
  });
  view.render(controller.getState());
  return { controller, root };
}

async function flushPromises(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

beforeEach(() => {
  document.body.replaceChildren();
});

describe("strategy backup view", () => {
  it("downloads an export and reports its generated file", async () => {
    const gateway = new ViewGateway();
    const { root } = mount(gateway);

    requiredButton(root, "#backup-export").click();
    await flushPromises();

    expect(gateway.exportCalls).toBe(1);
    expect(requiredElement(root, "#backup-export-status").textContent).toContain(
      "Downloaded 2 active root orders",
    );
    expect(requiredElement(root, "#backup-export-file").textContent).toBe(
      "stealth-orders-backup.json",
    );
  });

  it("renders immutable preview and per-entry partial import evidence", async () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    await controller.loadFile(makeFile(makeDocument()));

    expect(requiredElement(root, "#backup-candidate").hidden).toBe(false);
    expect(requiredElement(root, "#backup-file-meta").textContent).toContain(
      "Version 2 · lossless · 2 orders",
    );
    requiredButton(root, "#backup-review-import").click();

    expect(gateway.importCalls).toHaveLength(0);
    expect(requiredElement(root, "#backup-review").hidden).toBe(false);
    expect(root.querySelectorAll("#backup-preview-body tr")).toHaveLength(2);

    requiredButton(root, "#backup-import-submit").click();
    await flushPromises();

    expect(gateway.importCalls).toHaveLength(1);
    expect(requiredElement(root, "#backup-outcome").hidden).toBe(false);
    expect(requiredElement(root, "#backup-outcome-badge").textContent).toBe(
      "partial",
    );
    expect(root.querySelectorAll("#backup-results-body tr")).toHaveLength(2);
    expect(requiredElement(root, "#backup-server-warnings").textContent).toContain(
      "One entry was not created.",
    );
  });

  it("keeps export available but blocks confirmation while paused", async () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    await controller.loadFile(makeFile(makeDocument()));
    controller.reviewImport();
    controller.updateContext({
      connectionReady: true,
      engineState: "PAUSED",
      isAdmitting: false,
    });

    expect(requiredButton(root, "#backup-export").disabled).toBe(false);
    expect(requiredButton(root, "#backup-import-submit").disabled).toBe(true);
    expect(requiredButton(root, "#backup-import-submit").title).toContain(
      "RUNNING admission",
    );
  });

  it("shows the legacy migration warning before import review", async () => {
    const gateway = new ViewGateway();
    const { controller, root } = mount(gateway);
    await controller.loadFile(
      makeFile({
        version: 1,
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
    controller.reviewImport();

    expect(requiredElement(root, "#backup-review-format").textContent).toBe(
      "Version 1 · legacy migration",
    );
    expect(requiredElement(root, "#backup-review-warnings").textContent).toContain(
      "did not preserve Hotpoint replication",
    );
  });
});
