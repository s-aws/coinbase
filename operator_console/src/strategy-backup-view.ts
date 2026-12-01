import {
  canExportBackup,
  canImportBackup,
  type StrategyBackupFile,
  type StrategyBackupPreviewEntry,
  type StrategyBackupState,
  type StrategyBackupVariant,
} from "./strategy-backup";

export interface StrategyBackupViewCallbacks {
  readonly onExport: () => void;
  readonly onFileSelected: (file: StrategyBackupFile) => void;
  readonly onReviewImport: () => void;
  readonly onSubmitImport: () => void;
  readonly onCancelImportReview: () => void;
  readonly onDismissImportOutcome: () => void;
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Strategy backup element is missing: ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Strategy backup button is missing: ${selector}`);
  }
  return node;
}

function requiredFileInput(
  root: ParentNode,
  selector: string,
): HTMLInputElement {
  const node = root.querySelector<HTMLInputElement>(selector);
  if (node?.type !== "file") {
    throw new Error(`Strategy backup file input is missing: ${selector}`);
  }
  return node;
}

function setText(root: ParentNode, selector: string, value: string): void {
  requiredElement(root, selector).textContent = value;
}

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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

function formatBytes(value: number): string {
  if (value < 1024) {
    return `${value} B`;
  }
  if (value < 1024 * 1024) {
    return `${(value / 1024).toFixed(1)} KiB`;
  }
  return `${(value / (1024 * 1024)).toFixed(2)} MiB`;
}

function variantLabel(variant: StrategyBackupVariant): string {
  switch (variant) {
    case "v2":
      return "Version 2 · lossless";
    case "v1":
      return "Version 1 · legacy migration";
    case "legacy":
      return "Unversioned legacy migration";
  }
}

function outcomeTone(kind: string): string {
  switch (kind) {
    case "succeeded":
      return "positive";
    case "partial":
    case "not_sent":
      return "warning";
    case "rejected":
    case "unknown":
      return "critical";
    default:
      return "neutral";
  }
}

function appendPreviewRow(
  body: HTMLElement,
  entry: StrategyBackupPreviewEntry,
): void {
  const row = document.createElement("tr");
  for (const value of [
    String(entry.index + 1),
    entry.clientOrderId,
    entry.productId,
    entry.side,
  ]) {
    const cell = document.createElement("td");
    cell.textContent = value;
    row.append(cell);
  }
  body.append(row);
}

export class StrategyBackupView {
  readonly #root: HTMLElement;
  readonly #callbacks: StrategyBackupViewCallbacks;

  public constructor(
    root: HTMLElement,
    callbacks: StrategyBackupViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: StrategyBackupState): void {
    const exportButton = requiredButton(this.#root, "#backup-export");
    exportButton.disabled =
      state.exportStatus.phase === "exporting" ||
      !canExportBackup(state.context);
    exportButton.title = canExportBackup(state.context)
      ? "Download a lossless version 2 backup of active roots."
      : "The operator session must be live.";
    exportButton.textContent =
      state.exportStatus.phase === "exporting"
        ? "Exporting…"
        : "Export active roots";
    const exportStatus = requiredElement(this.#root, "#backup-export-status");
    exportStatus.className = `backup-status backup-status-${state.exportStatus.phase}`;
    exportStatus.textContent = state.exportStatus.detail;
    setText(
      this.#root,
      "#backup-export-file",
      state.exportStatus.fileName ?? "",
    );

    const busy =
      state.importPhase === "loading" || state.importPhase === "submitting";
    requiredButton(this.#root, "#backup-choose-file").disabled = busy;
    requiredFileInput(this.#root, "#backup-file-input").disabled = busy;
    requiredButton(this.#root, "#backup-review-import").disabled =
      state.importPhase !== "ready" || state.candidate === null;

    const validation = requiredElement(this.#root, "#backup-validation");
    validation.hidden = state.validationError === null;
    validation.textContent = state.validationError ?? "";

    const candidate = requiredElement(this.#root, "#backup-candidate");
    candidate.hidden = state.candidate === null;
    if (state.candidate !== null) {
      setText(this.#root, "#backup-file-name", state.candidate.fileName);
      setText(
        this.#root,
        "#backup-file-meta",
        `${formatBytes(state.candidate.fileSize)} · ${variantLabel(
          state.candidate.variant,
        )} · ${state.candidate.orderCount} order${
          state.candidate.orderCount === 1 ? "" : "s"
        }`,
      );
    }

    this.#renderReview(state);
    this.#renderOutcome(state);
  }

  #mount(): void {
    this.#root.innerHTML = `
      <section class="backup-card" aria-labelledby="backup-heading">
        <div class="backup-heading-row">
          <div>
            <p class="panel-kicker">Active-root portability</p>
            <h2 id="backup-heading">Backup and import</h2>
            <p>Export is read-only. Import is creation-only, non-atomic, and requires a frozen document review before RUNNING admission.</p>
          </div>
          <span class="read-only-chip"><span aria-hidden="true">◆</span> Versioned JSON</span>
        </div>

        <div class="backup-columns">
          <section class="backup-operation">
            <p class="panel-kicker">Lossless version 2</p>
            <h3>Export active roots</h3>
            <p>Downloads canonical create requests for active logical roots. Derived follow-ups are intentionally excluded.</p>
            <button type="button" id="backup-export" class="button button-secondary">Export active roots</button>
            <p id="backup-export-status" class="backup-status backup-status-idle" aria-live="polite"></p>
            <code id="backup-export-file" class="backup-file-name"></code>
          </section>

          <section class="backup-operation">
            <p class="panel-kicker">Reviewed creation</p>
            <h3>Import a backup</h3>
            <p>Version 2, version 1, and the historical unversioned document are accepted. The server validates every exact request.</p>
            <input id="backup-file-input" type="file" accept="application/json,.json" hidden />
            <div class="backup-file-actions">
              <button type="button" id="backup-choose-file" class="button button-secondary">Choose JSON file</button>
              <button type="button" id="backup-review-import" class="button button-primary" disabled>Review import</button>
            </div>
            <div id="backup-candidate" class="backup-candidate" hidden>
              <strong id="backup-file-name"></strong>
              <span id="backup-file-meta"></span>
            </div>
            <p id="backup-validation" class="intervention-validation" role="alert" hidden></p>
          </section>
        </div>

        <section id="backup-review" class="backup-review" aria-live="polite" hidden>
          <div class="intervention-review-heading">
            <div><p class="panel-kicker">Immutable document review</p><h3 id="backup-review-title">Review backup import</h3></div>
            <span id="backup-review-status" class="badge badge-warning">Review required</span>
          </div>
          <dl class="backup-review-facts">
            <div><dt>File</dt><dd id="backup-review-file"></dd></div>
            <div><dt>Format</dt><dd id="backup-review-format"></dd></div>
            <div><dt>Document entries</dt><dd id="backup-review-count"></dd></div>
            <div><dt>Declared count</dt><dd id="backup-review-declared"></dd></div>
          </dl>
          <div id="backup-review-warnings" class="backup-warnings"></div>
          <div class="table-scroll backup-preview-scroll">
            <table class="data-table backup-preview-table">
              <thead><tr><th>#</th><th>Logical client ID</th><th>Product</th><th>Side</th></tr></thead>
              <tbody id="backup-preview-body"></tbody>
            </table>
          </div>
          <p id="backup-preview-limit" class="limit-note" hidden></p>
          <div class="intervention-review-buttons">
            <button type="button" id="backup-review-cancel" class="button button-secondary">Back</button>
            <button type="button" id="backup-import-submit" class="button button-warning">Confirm import</button>
          </div>
        </section>

        <section id="backup-outcome" class="intervention-outcome" aria-live="assertive" hidden>
          <div class="intervention-outcome-heading">
            <div><p class="panel-kicker">Import outcome</p><h3 id="backup-outcome-title"></h3></div>
            <span id="backup-outcome-badge" class="badge badge-neutral"></span>
          </div>
          <p id="backup-outcome-detail"></p>
          <div id="backup-server-warnings" class="backup-warnings"></div>
          <div class="table-scroll backup-results-scroll" id="backup-results-scroll" hidden>
            <table class="data-table backup-results-table">
              <thead><tr><th>#</th><th>Result</th><th>Logical client ID</th><th>Product / side</th><th>Error</th></tr></thead>
              <tbody id="backup-results-body"></tbody>
            </table>
          </div>
          <button type="button" id="backup-outcome-dismiss" class="button button-secondary">Dismiss and inspect strategies</button>
        </section>
      </section>
    `;
  }

  #bindEvents(): void {
    requiredButton(this.#root, "#backup-export").addEventListener("click", () => {
      this.#callbacks.onExport();
    });
    const fileInput = requiredFileInput(this.#root, "#backup-file-input");
    requiredButton(this.#root, "#backup-choose-file").addEventListener(
      "click",
      () => {
        fileInput.value = "";
        fileInput.click();
      },
    );
    fileInput.addEventListener("change", () => {
      const file = fileInput.files?.[0];
      if (file !== undefined) {
        this.#callbacks.onFileSelected(file);
      }
      fileInput.value = "";
    });
    requiredButton(this.#root, "#backup-review-import").addEventListener(
      "click",
      () => {
        this.#callbacks.onReviewImport();
      },
    );
    requiredButton(this.#root, "#backup-import-submit").addEventListener(
      "click",
      () => {
        this.#callbacks.onSubmitImport();
      },
    );
    requiredButton(this.#root, "#backup-review-cancel").addEventListener(
      "click",
      () => {
        this.#callbacks.onCancelImportReview();
      },
    );
    requiredButton(this.#root, "#backup-outcome-dismiss").addEventListener(
      "click",
      () => {
        this.#callbacks.onDismissImportOutcome();
      },
    );
  }

  #renderReview(state: StrategyBackupState): void {
    const panel = requiredElement(this.#root, "#backup-review");
    const review = state.review;
    panel.hidden = review === null || state.importPhase === "outcome";
    if (review === null || state.importPhase === "outcome") {
      return;
    }
    setText(this.#root, "#backup-review-file", review.fileName);
    setText(this.#root, "#backup-review-format", variantLabel(review.variant));
    setText(this.#root, "#backup-review-count", String(review.orderCount));
    setText(
      this.#root,
      "#backup-review-declared",
      review.declaredCount === null ? "Not declared" : String(review.declaredCount),
    );
    const warnings = requiredElement(this.#root, "#backup-review-warnings");
    warnings.replaceChildren();
    for (const warning of review.warnings) {
      const item = document.createElement("p");
      item.textContent = warning;
      warnings.append(item);
    }
    const body = requiredElement(this.#root, "#backup-preview-body");
    body.replaceChildren();
    for (const entry of review.entries) {
      appendPreviewRow(body, entry);
    }
    const limit = requiredElement(this.#root, "#backup-preview-limit");
    limit.hidden = review.hiddenEntryCount === 0;
    limit.textContent =
      review.hiddenEntryCount === 0
        ? ""
        : `${review.hiddenEntryCount} additional entries are included in the immutable reviewed document.`;

    const canImport = canImportBackup(state.context);
    const submit = requiredButton(this.#root, "#backup-import-submit");
    submit.disabled = state.importPhase === "submitting" || !canImport;
    submit.title = canImport
      ? "Submit this exact reviewed document once."
      : "Import requires a live operator session and RUNNING admission.";
    submit.textContent =
      state.importPhase === "submitting"
        ? "Importing…"
        : state.importOutcome?.retryExactReview === true
          ? "Send exact reviewed import"
          : "Confirm import";
    requiredButton(this.#root, "#backup-review-cancel").disabled =
      state.importPhase === "submitting";
    setText(
      this.#root,
      "#backup-review-status",
      state.importPhase === "submitting" ? "Sending" : "Review required",
    );
  }

  #renderOutcome(state: StrategyBackupState): void {
    const panel = requiredElement(this.#root, "#backup-outcome");
    const outcome = state.importOutcome;
    panel.hidden = outcome === null;
    if (outcome === null) {
      return;
    }
    setText(this.#root, "#backup-outcome-title", outcome.title);
    setText(this.#root, "#backup-outcome-detail", outcome.detail);
    const badge = requiredElement(this.#root, "#backup-outcome-badge");
    badge.className = `badge badge-${outcomeTone(outcome.kind)}`;
    badge.textContent = outcome.kind.replaceAll("_", " ");

    const warnings = requiredElement(this.#root, "#backup-server-warnings");
    warnings.replaceChildren();
    for (const warning of outcome.result?.warnings ?? []) {
      const item = document.createElement("p");
      item.textContent = warning;
      warnings.append(item);
    }

    const resultsScroll = requiredElement(this.#root, "#backup-results-scroll");
    const body = requiredElement(this.#root, "#backup-results-body");
    body.replaceChildren();
    const results = outcome.result?.results ?? [];
    resultsScroll.hidden = results.length === 0;
    for (const [index, result] of results.slice(0, 100).entries()) {
      const record: Readonly<Record<string, unknown>> = isRecord(result)
        ? result
        : {};
      const succeeded = result.succeeded;
      const row = document.createElement("tr");
      const values = [
        String(index + 1),
        succeeded ? "Succeeded" : "Failed",
        stringField(record, "client_order_id") ??
          stringField(record, "requested_client_order_id") ??
          "Not available",
        [stringField(record, "product_id"), stringField(record, "side")]
          .filter((value): value is string => value !== null)
          .join(" · ") || "Not available",
        stringField(record, "error") ?? "—",
      ];
      for (const value of values) {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      }
      body.append(row);
    }
    requiredButton(this.#root, "#backup-outcome-dismiss").hidden =
      state.importPhase !== "outcome";
  }
}
