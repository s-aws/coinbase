import type {
  EngineState,
  StealthBackupExportV2,
  StealthBackupImportDocument,
  StealthExportResult,
  StealthImportResult,
} from "./protocol/generated/operator-api";
import type { ParamsFor } from "./protocol/contracts";
import {
  OperatorOutcomeUnknownError,
  OperatorRequestNotSentError,
  OperatorRpcError,
} from "./protocol/session";

export interface StrategyBackupGateway {
  exportStealthOrders(): Promise<StealthExportResult>;
  importStealthOrders(
    params: ParamsFor<"v1.stealth.import">,
  ): Promise<StealthImportResult>;
}

export interface StrategyBackupFile {
  readonly name: string;
  readonly size: number;
  text(): Promise<string>;
}

export interface StrategyBackupContext {
  readonly connectionReady: boolean;
  readonly engineState: EngineState | null;
  readonly isAdmitting: boolean;
}

export type StrategyBackupVariant = "v2" | "v1" | "legacy";

export interface StrategyBackupPreviewEntry {
  readonly index: number;
  readonly clientOrderId: string;
  readonly productId: string;
  readonly side: string;
}

export interface StrategyBackupCandidate {
  readonly fileName: string;
  readonly fileSize: number;
  readonly variant: StrategyBackupVariant;
  readonly declaredCount: number | null;
  readonly orderCount: number;
  readonly entries: readonly StrategyBackupPreviewEntry[];
  readonly hiddenEntryCount: number;
  readonly warnings: readonly string[];
  readonly document: StealthBackupImportDocument;
}

export interface StrategyBackupReview extends StrategyBackupCandidate {
  readonly fingerprint: string;
}

export type StrategyBackupExportPhase =
  | "idle"
  | "exporting"
  | "succeeded"
  | "failed";

export interface StrategyBackupExportStatus {
  readonly phase: StrategyBackupExportPhase;
  readonly detail: string;
  readonly fileName: string | null;
  readonly orderCount: number | null;
}

export type StrategyBackupImportPhase =
  | "empty"
  | "loading"
  | "ready"
  | "reviewing"
  | "submitting"
  | "outcome";

export type StrategyBackupImportOutcomeKind =
  | "succeeded"
  | "partial"
  | "not_sent"
  | "rejected"
  | "unknown";

export interface StrategyBackupImportOutcome {
  readonly kind: StrategyBackupImportOutcomeKind;
  readonly title: string;
  readonly detail: string;
  readonly result: StealthImportResult | null;
  readonly retryExactReview: boolean;
}

export interface StrategyBackupState {
  readonly context: StrategyBackupContext;
  readonly exportStatus: StrategyBackupExportStatus;
  readonly importPhase: StrategyBackupImportPhase;
  readonly candidate: StrategyBackupCandidate | null;
  readonly review: StrategyBackupReview | null;
  readonly importOutcome: StrategyBackupImportOutcome | null;
  readonly validationError: string | null;
}

type StrategyBackupListener = (state: StrategyBackupState) => void;
type StrategyBackupDownloader = (
  document: StealthBackupExportV2,
) => string;

export const MAX_BACKUP_FILE_BYTES = 5 * 1024 * 1024;
const MAX_PREVIEW_ENTRIES = 100;

const EMPTY_CONTEXT: StrategyBackupContext = {
  connectionReady: false,
  engineState: null,
  isAdmitting: false,
};

const EMPTY_EXPORT_STATUS: StrategyBackupExportStatus = {
  phase: "idle",
  detail: "Export is available once the operator session is live.",
  fileName: null,
  orderCount: null,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function optionalCount(value: unknown): number | null | undefined {
  if (value === undefined) {
    return null;
  }
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) {
    return value;
  }
  return undefined;
}

function stringField(
  value: Readonly<Record<string, unknown>>,
  field: string,
): string | null {
  const fieldValue = value[field];
  return typeof fieldValue === "string" && fieldValue !== ""
    ? fieldValue
    : null;
}

function previewEntry(
  value: Readonly<Record<string, unknown>>,
  index: number,
): StrategyBackupPreviewEntry {
  return {
    index,
    clientOrderId:
      stringField(value, "client_order_id") ??
      stringField(value, "stealth_order_id") ??
      "Not available",
    productId: stringField(value, "product_id") ?? "Not available",
    side: stringField(value, "side") ?? "Not available",
  };
}

function parseBackupDocument(
  parsed: unknown,
  fileName: string,
  fileSize: number,
): StrategyBackupCandidate {
  if (!isRecord(parsed)) {
    throw new Error("Backup JSON must contain one supported document object.");
  }
  const count = optionalCount(parsed.count);
  if (count === undefined) {
    throw new Error("Backup count must be a non-negative whole number when present.");
  }
  if (!Array.isArray(parsed.orders)) {
    throw new Error("Backup document must contain an orders array.");
  }
  if (parsed.orders.length === 0) {
    throw new Error("Backup document contains no orders to import.");
  }
  if (!parsed.orders.every(isRecord)) {
    throw new Error("Every backup order entry must be an object.");
  }

  let variant: StrategyBackupVariant;
  if (parsed.version === 2) {
    if (parsed.schema !== "coinbase.stealth-orders") {
      throw new Error(
        "Version 2 backups require schema coinbase.stealth-orders.",
      );
    }
    variant = "v2";
  } else if (parsed.version === 1) {
    variant = "v1";
  } else if (
    !("version" in parsed) &&
    parsed.type === "export_active_stealth_orders_response"
  ) {
    variant = "legacy";
  } else {
    throw new Error(
      "Unsupported backup document. Expected version 2, version 1, or the legacy export marker.",
    );
  }

  const warnings: string[] = [];
  if (variant !== "v2") {
    warnings.push(
      "This legacy backup did not preserve Hotpoint replication. Imported roots will default enable_hotpoint_replication to false.",
    );
  }
  if (count !== null && count !== parsed.orders.length) {
    warnings.push(
      `Declared count ${count} does not match ${parsed.orders.length} order entries. The server will validate the document before import.`,
    );
  }
  const entries = parsed.orders
    .slice(0, MAX_PREVIEW_ENTRIES)
    .map((entry, index) => previewEntry(entry, index));
  return {
    fileName,
    fileSize,
    variant,
    declaredCount: count,
    orderCount: parsed.orders.length,
    entries,
    hiddenEntryCount: Math.max(0, parsed.orders.length - entries.length),
    warnings,
    document: parsed as unknown as StealthBackupImportDocument,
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

function safeFileStamp(exportedAt: string): string {
  const parsed = new Date(exportedAt);
  const source = Number.isNaN(parsed.getTime())
    ? new Date().toISOString()
    : parsed.toISOString();
  return source.replaceAll(":", "-").replaceAll(".", "-");
}

export function downloadBackupDocument(
  documentValue: StealthBackupExportV2,
): string {
  const fileName = `stealth-orders-backup-${safeFileStamp(
    documentValue.exported_at,
  )}.json`;
  const blob = new Blob([JSON.stringify(documentValue, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return fileName;
}

export function canExportBackup(context: StrategyBackupContext): boolean {
  return context.connectionReady;
}

export function canImportBackup(context: StrategyBackupContext): boolean {
  return (
    context.connectionReady &&
    context.engineState === "RUNNING" &&
    context.isAdmitting
  );
}

export class StrategyBackupController {
  readonly #gateway: StrategyBackupGateway;
  readonly #downloader: StrategyBackupDownloader;
  readonly #listeners = new Set<StrategyBackupListener>();
  #state: StrategyBackupState;

  public constructor(
    gateway: StrategyBackupGateway,
    downloader: StrategyBackupDownloader = downloadBackupDocument,
  ) {
    this.#gateway = gateway;
    this.#downloader = downloader;
    this.#state = {
      context: EMPTY_CONTEXT,
      exportStatus: EMPTY_EXPORT_STATUS,
      importPhase: "empty",
      candidate: null,
      review: null,
      importOutcome: null,
      validationError: null,
    };
  }

  public getState(): StrategyBackupState {
    return this.#state;
  }

  public subscribe(listener: StrategyBackupListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }

  public updateContext(context: StrategyBackupContext): void {
    this.#state = { ...this.#state, context };
    this.#emit();
  }

  public async exportBackup(): Promise<void> {
    if (this.#state.exportStatus.phase === "exporting") {
      return;
    }
    if (!canExportBackup(this.#state.context)) {
      this.#state = {
        ...this.#state,
        exportStatus: {
          phase: "failed",
          detail: "Export was not sent because the operator session is not live.",
          fileName: null,
          orderCount: null,
        },
      };
      this.#emit();
      return;
    }
    this.#state = {
      ...this.#state,
      exportStatus: {
        phase: "exporting",
        detail: "Requesting a lossless active-root backup…",
        fileName: null,
        orderCount: null,
      },
    };
    this.#emit();
    try {
      const result = await this.#gateway.exportStealthOrders();
      const fileName = this.#downloader(result.document);
      this.#state = {
        ...this.#state,
        exportStatus: {
          phase: "succeeded",
          detail: `Downloaded ${result.document.count} active root order${
            result.document.count === 1 ? "" : "s"
          }.`,
          fileName,
          orderCount: result.document.count,
        },
      };
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      this.#state = {
        ...this.#state,
        exportStatus: {
          phase: "failed",
          detail: `Export failed: ${detail}`,
          fileName: null,
          orderCount: null,
        },
      };
    }
    this.#emit();
  }

  public async loadFile(file: StrategyBackupFile): Promise<void> {
    if (this.#state.importPhase === "submitting") {
      return;
    }
    this.#state = {
      ...this.#state,
      importPhase: "loading",
      candidate: null,
      review: null,
      importOutcome: null,
      validationError: null,
    };
    this.#emit();
    if (file.size > MAX_BACKUP_FILE_BYTES) {
      this.#fileValidationFailed(
        `Backup file exceeds the ${MAX_BACKUP_FILE_BYTES / (1024 * 1024)} MiB review limit.`,
      );
      return;
    }
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as unknown;
      const candidate = parseBackupDocument(parsed, file.name, file.size);
      this.#state = {
        ...this.#state,
        importPhase: "ready",
        candidate,
        review: null,
        importOutcome: null,
        validationError: null,
      };
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      this.#fileValidationFailed(`Backup file could not be reviewed: ${detail}`);
      return;
    }
    this.#emit();
  }

  public reviewImport(): void {
    if (this.#state.importPhase !== "ready" || this.#state.candidate === null) {
      return;
    }
    this.#state = {
      ...this.#state,
      importPhase: "reviewing",
      review: deepFreeze({
        ...this.#state.candidate,
        fingerprint: JSON.stringify(this.#state.candidate.document),
      }),
      importOutcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public cancelImportReview(): void {
    if (this.#state.importPhase !== "reviewing") {
      return;
    }
    this.#state = {
      ...this.#state,
      importPhase: "ready",
      review: null,
      importOutcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public dismissImportOutcome(): void {
    if (this.#state.importPhase !== "outcome") {
      return;
    }
    this.#state = {
      ...this.#state,
      importPhase: "empty",
      candidate: null,
      review: null,
      importOutcome: null,
      validationError: null,
    };
    this.#emit();
  }

  public async submitImport(): Promise<void> {
    const review = this.#state.review;
    if (review === null || this.#state.importPhase !== "reviewing") {
      return;
    }
    if (JSON.stringify(review.document) !== review.fingerprint) {
      this.#fileValidationFailed(
        "The reviewed backup document changed in memory. Choose the file again.",
      );
      return;
    }
    if (!canImportBackup(this.#state.context)) {
      this.#state = {
        ...this.#state,
        importOutcome: {
          kind: "not_sent",
          title: "Import not sent",
          detail:
            "Import requires a live operator session and RUNNING admission.",
          result: null,
          retryExactReview: true,
        },
      };
      this.#emit();
      return;
    }
    this.#state = {
      ...this.#state,
      importPhase: "submitting",
      importOutcome: null,
      validationError: null,
    };
    this.#emit();
    try {
      const result = await this.#gateway.importStealthOrders({
        document: review.document,
      });
      const failed = result.total - result.imported;
      this.#state = {
        ...this.#state,
        importPhase: "outcome",
        importOutcome: {
          kind: result.outcome,
          title:
            result.outcome === "succeeded"
              ? "Backup import completed"
              : "Backup import completed partially",
          detail:
            result.outcome === "succeeded"
              ? `${result.imported}/${result.total} root orders were imported.`
              : `${result.imported}/${result.total} root orders were imported; ${failed} failed. Successful entries are durable and must not be replayed as a batch.`,
          result,
          retryExactReview: false,
        },
      };
    } catch (error) {
      this.#state = this.#stateForImportError(error);
    }
    this.#emit();
  }

  #stateForImportError(error: unknown): StrategyBackupState {
    if (error instanceof OperatorRequestNotSentError) {
      return {
        ...this.#state,
        importPhase: "reviewing",
        importOutcome: {
          kind: "not_sent",
          title: "Import not sent",
          detail: error.message,
          result: null,
          retryExactReview: true,
        },
      };
    }
    if (error instanceof OperatorOutcomeUnknownError) {
      return {
        ...this.#state,
        importPhase: "outcome",
        importOutcome: {
          kind: "unknown",
          title: "Import outcome unknown",
          detail: `${error.message} Do not retry the document. Inspect the authoritative strategy projection for any successfully created roots.`,
          result: null,
          retryExactReview: false,
        },
      };
    }
    if (error instanceof OperatorRpcError) {
      return {
        ...this.#state,
        importPhase: "outcome",
        importOutcome: {
          kind: "rejected",
          title: "Server rejected the import",
          detail: rpcErrorDetail(error),
          result: null,
          retryExactReview: false,
        },
      };
    }
    const detail = error instanceof Error ? error.message : String(error);
    return {
      ...this.#state,
      importPhase: "outcome",
      importOutcome: {
        kind: "unknown",
        title: "Import outcome unknown",
        detail: `${detail}. The client cannot prove whether entries were created. Do not retry until projections are inspected.`,
        result: null,
        retryExactReview: false,
      },
    };
  }

  #fileValidationFailed(detail: string): void {
    this.#state = {
      ...this.#state,
      importPhase: "empty",
      candidate: null,
      review: null,
      importOutcome: null,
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
