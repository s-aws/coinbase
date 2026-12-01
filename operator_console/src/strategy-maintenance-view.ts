import type {
  StrategyMaintenanceDraft,
  StrategyMaintenanceKind,
  StrategyMaintenanceReview,
  StrategyMaintenanceState,
} from "./strategy-maintenance";

export interface StrategyMaintenanceViewCallbacks {
  readonly onDraftChange: (
    field: keyof StrategyMaintenanceDraft,
    value: string,
  ) => void;
  readonly onReview: (kind: StrategyMaintenanceKind) => void;
  readonly onSubmit: () => void;
  readonly onCancelReview: () => void;
  readonly onDismissOutcome: () => void;
}

const REVIEW_TITLES: Readonly<Record<StrategyMaintenanceKind, string>> = {
  target: "Update future target movement",
  replacement: "Update future replacement ceiling",
  price: "Update root price reveal condition",
};

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Strategy maintenance element is missing: ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Strategy maintenance button is missing: ${selector}`);
  }
  return node;
}

function requiredInput(root: ParentNode, selector: string): HTMLInputElement {
  const node = root.querySelector<HTMLInputElement>(selector);
  if (node === null) {
    throw new Error(`Strategy maintenance input is missing: ${selector}`);
  }
  return node;
}

function requiredSelect(root: ParentNode, selector: string): HTMLSelectElement {
  const node = root.querySelector<HTMLSelectElement>(selector);
  if (node === null) {
    throw new Error(`Strategy maintenance select is missing: ${selector}`);
  }
  return node;
}

function setText(root: ParentNode, selector: string, value: string): void {
  requiredElement(root, selector).textContent = value;
}

function shortId(value: string): string {
  return value.length > 24
    ? `${value.slice(0, 10)}…${value.slice(-7)}`
    : value;
}

function reviewRequest(review: StrategyMaintenanceReview): string {
  switch (review.kind) {
    case "target":
      return `${review.request.target_movement} (${review.request.target_movement_type})`;
    case "replacement":
      return `${review.request.max_order_replacements} maximum replacements`;
    case "price":
      return `threshold ${review.request.price_threshold} · hold ${
        review.request.hold_duration_seconds === null
          ? "none"
          : `${review.request.hold_duration_seconds} seconds`
      }`;
  }
}

function outcomeTone(kind: string): string {
  switch (kind) {
    case "succeeded":
      return "positive";
    case "not_sent":
      return "warning";
    case "rejected":
    case "unknown":
      return "critical";
    default:
      return "neutral";
  }
}

export class StrategyMaintenanceView {
  readonly #root: HTMLElement;
  readonly #callbacks: StrategyMaintenanceViewCallbacks;

  public constructor(
    root: HTMLElement,
    callbacks: StrategyMaintenanceViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: StrategyMaintenanceState): void {
    const rootOrder = state.context.rootOrder;
    setText(
      this.#root,
      "#maintenance-root-product",
      rootOrder?.product_id ?? "No root selected",
    );
    setText(
      this.#root,
      "#maintenance-root-identity",
      rootOrder === null
        ? "Select a strategy family with an available root."
        : `${rootOrder.side ?? "—"} · ${shortId(rootOrder.client_order_id)}`,
    );

    const fields: readonly Readonly<{
      selector: string;
      key: Exclude<keyof StrategyMaintenanceDraft, "targetMovementType">;
    }>[] = [
      { selector: "#maintenance-target-movement", key: "targetMovement" },
      { selector: "#maintenance-replacement-limit", key: "replacementLimit" },
      { selector: "#maintenance-price-threshold", key: "priceThreshold" },
      { selector: "#maintenance-hold-duration", key: "holdDurationSeconds" },
    ];
    const fieldsLocked = state.phase !== "idle";
    for (const field of fields) {
      const input = requiredInput(this.#root, field.selector);
      if (input.value !== state.draft[field.key]) {
        input.value = state.draft[field.key];
      }
      input.disabled = fieldsLocked;
    }
    const targetType = requiredSelect(
      this.#root,
      "#maintenance-target-type",
    );
    targetType.value = state.draft.targetMovementType;
    targetType.disabled = fieldsLocked;

    for (const kind of ["target", "replacement", "price"] as const) {
      const gate = state.availability[kind];
      const button = requiredButton(
        this.#root,
        `[data-maintenance-kind="${kind}"]`,
      );
      button.disabled = fieldsLocked || !gate.enabled;
      button.title = gate.reason;
      setText(
        this.#root,
        `[data-maintenance-reason="${kind}"]`,
        gate.reason,
      );
    }

    const validation = requiredElement(
      this.#root,
      "#maintenance-validation",
    );
    validation.hidden = state.validationError === null;
    validation.textContent = state.validationError ?? "";
    this.#renderReview(state);
    this.#renderOutcome(state);
  }

  #mount(): void {
    this.#root.innerHTML = `
      <section class="maintenance-card" aria-labelledby="maintenance-heading">
        <div class="intervention-heading-row">
          <div>
            <p class="panel-kicker">Root-owned strategy</p>
            <h3 id="maintenance-heading">Strategy maintenance</h3>
            <p>Each edit is reviewed and submitted independently against the original root <code>client_order_id</code>.</p>
          </div>
          <div class="intervention-target">
            <strong id="maintenance-root-product">No root selected</strong>
            <span id="maintenance-root-identity">Select a strategy family with an available root.</span>
            <span class="badge badge-neutral">RUNNING / PAUSED</span>
          </div>
        </div>

        <div class="maintenance-editors">
          <section class="maintenance-editor">
            <div class="maintenance-editor-heading">
              <div><strong>Future target movement</strong><span>Root authority for future execution planning.</span></div>
              <button type="button" class="button" data-maintenance-kind="target">Review target</button>
            </div>
            <div class="maintenance-fields">
              <label><span>Movement</span><input id="maintenance-target-movement" inputmode="decimal" autocomplete="off" /></label>
              <label><span>Type</span><select id="maintenance-target-type"><option value="P">Percentage (P)</option><option value="A">Absolute (A)</option></select></label>
            </div>
            <p data-maintenance-reason="target"></p>
          </section>

          <section class="maintenance-editor">
            <div class="maintenance-editor-heading">
              <div><strong>Future replacement ceiling</strong><span>Does not reset replacements already consumed.</span></div>
              <button type="button" class="button" data-maintenance-kind="replacement">Review ceiling</button>
            </div>
            <div class="maintenance-fields one-column">
              <label><span>Maximum replacements</span><input id="maintenance-replacement-limit" inputmode="numeric" autocomplete="off" /></label>
            </div>
            <p data-maintenance-reason="replacement"></p>
          </section>

          <section class="maintenance-editor">
            <div class="maintenance-editor-heading">
              <div><strong>Price reveal condition</strong><span>Available only for a price-conditioned root.</span></div>
              <button type="button" class="button" data-maintenance-kind="price">Review condition</button>
            </div>
            <div class="maintenance-fields">
              <label><span>Price threshold</span><input id="maintenance-price-threshold" inputmode="decimal" autocomplete="off" /></label>
              <label><span>Hold seconds <small>blank = none</small></span><input id="maintenance-hold-duration" inputmode="numeric" autocomplete="off" /></label>
            </div>
            <p data-maintenance-reason="price"></p>
          </section>
        </div>

        <p id="maintenance-validation" class="intervention-validation" role="alert" hidden></p>

        <section id="maintenance-review" class="intervention-review" aria-live="polite" hidden>
          <div class="intervention-review-heading">
            <div><p class="panel-kicker">Immutable review</p><h4 id="maintenance-review-title"></h4></div>
            <span id="maintenance-review-status" class="badge badge-warning">Review required</span>
          </div>
          <dl class="intervention-review-facts">
            <div><dt>Product</dt><dd id="maintenance-review-product"></dd></div>
            <div><dt>Root client ID</dt><dd><code id="maintenance-review-id"></code></dd></div>
            <div><dt>Current state</dt><dd id="maintenance-review-state"></dd></div>
            <div><dt>Exact request</dt><dd id="maintenance-review-request"></dd></div>
          </dl>
          <p id="maintenance-review-warning" class="intervention-warning"></p>
          <div class="intervention-review-buttons">
            <button type="button" id="maintenance-review-cancel" class="button button-secondary">Back</button>
            <button type="button" id="maintenance-review-submit" class="button button-warning">Confirm one edit</button>
          </div>
        </section>

        <section id="maintenance-outcome" class="intervention-outcome" aria-live="assertive" hidden>
          <div class="intervention-outcome-heading">
            <div><p class="panel-kicker">Maintenance outcome</p><h4 id="maintenance-outcome-title"></h4></div>
            <span id="maintenance-outcome-badge" class="badge badge-neutral"></span>
          </div>
          <p id="maintenance-outcome-detail"></p>
          <dl id="maintenance-outcome-evidence" class="intervention-outcome-evidence"></dl>
          <button type="button" id="maintenance-outcome-dismiss" class="button button-secondary">Dismiss and inspect projection</button>
        </section>
      </section>
    `;
  }

  #bindEvents(): void {
    this.#root.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) {
        return;
      }
      const action = event.target.closest<HTMLButtonElement>(
        "[data-maintenance-kind]",
      );
      const kind = action?.dataset.maintenanceKind;
      if (kind === "target" || kind === "replacement" || kind === "price") {
        this.#callbacks.onReview(kind);
        return;
      }
      if (event.target.closest("#maintenance-review-submit") !== null) {
        this.#callbacks.onSubmit();
        return;
      }
      if (event.target.closest("#maintenance-review-cancel") !== null) {
        this.#callbacks.onCancelReview();
        return;
      }
      if (event.target.closest("#maintenance-outcome-dismiss") !== null) {
        this.#callbacks.onDismissOutcome();
      }
    });

    const inputs: readonly Readonly<{
      selector: string;
      field: Exclude<keyof StrategyMaintenanceDraft, "targetMovementType">;
    }>[] = [
      { selector: "#maintenance-target-movement", field: "targetMovement" },
      { selector: "#maintenance-replacement-limit", field: "replacementLimit" },
      { selector: "#maintenance-price-threshold", field: "priceThreshold" },
      { selector: "#maintenance-hold-duration", field: "holdDurationSeconds" },
    ];
    for (const input of inputs) {
      requiredInput(this.#root, input.selector).addEventListener(
        "input",
        (event) => {
          if (event.currentTarget instanceof HTMLInputElement) {
            this.#callbacks.onDraftChange(input.field, event.currentTarget.value);
          }
        },
      );
    }
    requiredSelect(this.#root, "#maintenance-target-type").addEventListener(
      "change",
      (event) => {
        if (event.currentTarget instanceof HTMLSelectElement) {
          this.#callbacks.onDraftChange(
            "targetMovementType",
            event.currentTarget.value,
          );
        }
      },
    );
  }

  #renderReview(state: StrategyMaintenanceState): void {
    const panel = requiredElement(this.#root, "#maintenance-review");
    const review = state.review;
    panel.hidden = review === null || state.phase === "outcome";
    if (review === null || state.phase === "outcome") {
      return;
    }
    setText(this.#root, "#maintenance-review-title", REVIEW_TITLES[review.kind]);
    setText(
      this.#root,
      "#maintenance-review-product",
      `${review.target.productId} · ${review.target.side}`,
    );
    setText(this.#root, "#maintenance-review-id", review.target.clientOrderId);
    setText(
      this.#root,
      "#maintenance-review-state",
      `${review.target.status} · updated ${review.target.updatedAt ?? "not available"}`,
    );
    setText(this.#root, "#maintenance-review-request", reviewRequest(review));
    setText(this.#root, "#maintenance-review-warning", review.warning);

    const gate = state.availability[review.kind];
    const submit = requiredButton(this.#root, "#maintenance-review-submit");
    submit.disabled = state.phase === "submitting" || !gate.enabled;
    submit.title = gate.reason;
    submit.textContent =
      state.phase === "submitting"
        ? "Sending…"
        : state.outcome?.retryExactReview === true
          ? "Send exact reviewed edit"
          : "Confirm one edit";
    requiredButton(this.#root, "#maintenance-review-cancel").disabled =
      state.phase === "submitting";
    setText(
      this.#root,
      "#maintenance-review-status",
      state.phase === "submitting" ? "Sending" : "Review required",
    );
  }

  #renderOutcome(state: StrategyMaintenanceState): void {
    const panel = requiredElement(this.#root, "#maintenance-outcome");
    const outcome = state.outcome;
    panel.hidden = outcome === null;
    if (outcome === null) {
      return;
    }
    setText(this.#root, "#maintenance-outcome-title", outcome.title);
    setText(this.#root, "#maintenance-outcome-detail", outcome.detail);
    const badge = requiredElement(this.#root, "#maintenance-outcome-badge");
    badge.className = `badge badge-${outcomeTone(outcome.kind)}`;
    badge.textContent = outcome.kind.replaceAll("_", " ");
    const evidence = requiredElement(
      this.#root,
      "#maintenance-outcome-evidence",
    );
    evidence.replaceChildren();
    for (const item of outcome.evidence) {
      const wrapper = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = item.label;
      detail.textContent = item.value;
      wrapper.append(term, detail);
      evidence.append(wrapper);
    }
    requiredButton(this.#root, "#maintenance-outcome-dismiss").hidden =
      state.phase !== "outcome";
  }
}
