import type {
  MoveInterventionDraft,
  StrategyInterventionKind,
  StrategyInterventionState,
} from "./strategy-interventions";
import type { StealthMoveReason } from "./protocol/generated/operator-api";

export interface StrategyInterventionViewCallbacks {
  readonly onReview: (kind: StrategyInterventionKind) => void;
  readonly onMoveDraftChange: (
    field: keyof MoveInterventionDraft,
    value: string,
  ) => void;
  readonly onSubmit: () => void;
  readonly onCancelReview: () => void;
  readonly onDismissOutcome: () => void;
}

const ACTION_LABELS: Readonly<Record<StrategyInterventionKind, string>> = {
  cancel: "Cancel",
  rehide: "Rehide",
  reprice: "Reprice now",
  move: "Review move",
};

const REVIEW_LABELS: Readonly<Record<StrategyInterventionKind, string>> = {
  cancel: "Cancel logical strategy",
  rehide: "Rehide revealed order",
  reprice: "Run manual reprice",
  move: "Move revealed placement",
};

const MOVE_REASON_LABELS: Readonly<Record<StealthMoveReason, string>> = {
  manual_user_move: "Manual user move",
  operator_reprice: "Operator reprice",
};

function requiredElement(
  root: ParentNode,
  selector: string,
): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Intervention element is missing: ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Intervention button is missing: ${selector}`);
  }
  return node;
}

function requiredInput(
  root: ParentNode,
  selector: string,
): HTMLInputElement {
  const node = root.querySelector<HTMLInputElement>(selector);
  if (node === null) {
    throw new Error(`Intervention input is missing: ${selector}`);
  }
  return node;
}

function requiredSelect(
  root: ParentNode,
  selector: string,
): HTMLSelectElement {
  const node = root.querySelector<HTMLSelectElement>(selector);
  if (node === null) {
    throw new Error(`Intervention select is missing: ${selector}`);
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

function formatPrice(value: number | null): string {
  if (value === null) {
    return "Not available";
  }
  return new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 8,
  }).format(value);
}

function outcomeTone(kind: string): string {
  switch (kind) {
    case "succeeded":
      return "positive";
    case "accepted_pending":
    case "not_sent":
      return "warning";
    case "rejected":
    case "unknown":
      return "critical";
    default:
      return "neutral";
  }
}

function statusTone(status: string | undefined): string {
  switch (status) {
    case "HIDDEN":
    case "RUNNING":
      return "positive";
    case "PENDING":
    case "TRIGGERED":
    case "REVEALED":
      return "warning";
    case "ERROR":
      return "critical";
    default:
      return "neutral";
  }
}

export class StrategyInterventionView {
  readonly #root: HTMLElement;
  readonly #callbacks: StrategyInterventionViewCallbacks;

  public constructor(
    root: HTMLElement,
    callbacks: StrategyInterventionViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: StrategyInterventionState): void {
    const order = state.context.selectedOrder;
    setText(
      this.#root,
      "#intervention-target-product",
      order?.product_id ?? "No strategy selected",
    );
    setText(
      this.#root,
      "#intervention-target-identity",
      order === null
        ? "Select an order from the strategy tree."
        : `${order.side ?? "—"} · ${shortId(order.client_order_id)}`,
    );
    const status = requiredElement(this.#root, "#intervention-target-status");
    status.textContent = order?.status ?? "Unavailable";
    status.className = `badge badge-${statusTone(order?.status)}`;

    const actionLocked = state.phase !== "idle";
    for (const kind of [
      "cancel",
      "rehide",
      "reprice",
      "move",
    ] as const) {
      const availability = state.availability[kind];
      const button = requiredButton(
        this.#root,
        `[data-intervention-kind="${kind}"]`,
      );
      button.disabled = actionLocked || !availability.enabled;
      button.title = availability.reason;
      setText(
        this.#root,
        `[data-intervention-reason="${kind}"]`,
        availability.reason,
      );
    }

    const movePrice = requiredInput(this.#root, "#intervention-move-price");
    const moveReason = requiredSelect(this.#root, "#intervention-move-reason");
    const moveNotes = requiredInput(this.#root, "#intervention-move-notes");
    if (movePrice.value !== state.moveDraft.newLimitPrice) {
      movePrice.value = state.moveDraft.newLimitPrice;
    }
    if (moveNotes.value !== state.moveDraft.notes) {
      moveNotes.value = state.moveDraft.notes;
    }
    if (moveReason.value !== state.moveDraft.reason) {
      moveReason.value = state.moveDraft.reason;
    }
    movePrice.disabled = state.phase === "submitting" || state.phase === "outcome";
    moveReason.disabled = movePrice.disabled;
    moveNotes.disabled = movePrice.disabled;

    const validation = requiredElement(this.#root, "#intervention-validation");
    validation.hidden = state.validationError === null;
    validation.textContent = state.validationError ?? "";

    this.#renderReview(state);
    this.#renderOutcome(state);
  }

  #mount(): void {
    this.#root.innerHTML = `
      <section class="intervention-card" aria-labelledby="intervention-heading">
        <div class="intervention-heading-row">
          <div>
            <p class="panel-kicker">Reviewed commands</p>
            <h3 id="intervention-heading">Operator interventions</h3>
            <p>Commands target the selected logical <code>client_order_id</code>. Projections remain authoritative.</p>
          </div>
          <div class="intervention-target">
            <strong id="intervention-target-product">No strategy selected</strong>
            <span id="intervention-target-identity">Select an order from the strategy tree.</span>
            <span id="intervention-target-status" class="badge badge-neutral">Unavailable</span>
          </div>
        </div>

        <div class="intervention-actions">
          <div class="intervention-action intervention-action-cancel">
            <button type="button" class="button" data-intervention-kind="cancel">Cancel</button>
            <span data-intervention-reason="cancel"></span>
          </div>
          <div class="intervention-action">
            <button type="button" class="button" data-intervention-kind="rehide">Rehide</button>
            <span data-intervention-reason="rehide"></span>
          </div>
          <div class="intervention-action">
            <button type="button" class="button" data-intervention-kind="reprice">Reprice now</button>
            <span data-intervention-reason="reprice"></span>
          </div>
        </div>

        <div class="move-editor">
          <div class="move-editor-heading">
            <div>
              <strong>Move revealed placement</strong>
              <span>Audited cancel-and-replace at a new limit price.</span>
            </div>
            <button type="button" class="button" data-intervention-kind="move">Review move</button>
          </div>
          <div class="move-editor-fields">
            <label>
              <span>New limit price</span>
              <input id="intervention-move-price" inputmode="decimal" autocomplete="off" />
            </label>
            <label>
              <span>Audit reason</span>
              <select id="intervention-move-reason">
                <option value="manual_user_move">Manual user move</option>
                <option value="operator_reprice">Operator reprice</option>
              </select>
            </label>
            <label>
              <span>Operator notes <small>optional</small></span>
              <input id="intervention-move-notes" autocomplete="off" />
            </label>
          </div>
          <p data-intervention-reason="move"></p>
        </div>

        <p id="intervention-validation" class="intervention-validation" role="alert" hidden></p>

        <section id="intervention-review" class="intervention-review" aria-live="polite" hidden>
          <div class="intervention-review-heading">
            <div>
              <p class="panel-kicker">Immutable review</p>
              <h4 id="intervention-review-title"></h4>
            </div>
            <span id="intervention-review-status" class="badge badge-warning">Review required</span>
          </div>
          <dl class="intervention-review-facts">
            <div><dt>Product</dt><dd id="intervention-review-product"></dd></div>
            <div><dt>Logical client ID</dt><dd><code id="intervention-review-id"></code></dd></div>
            <div><dt>Current state</dt><dd id="intervention-review-state"></dd></div>
            <div><dt>Request</dt><dd id="intervention-review-request"></dd></div>
          </dl>
          <p id="intervention-review-warning" class="intervention-warning"></p>
          <div class="intervention-review-buttons">
            <button type="button" id="intervention-review-cancel" class="button button-secondary">Back</button>
            <button type="button" id="intervention-review-submit" class="button button-danger">Confirm and send</button>
          </div>
        </section>

        <section id="intervention-outcome" class="intervention-outcome" aria-live="assertive" hidden>
          <div class="intervention-outcome-heading">
            <div>
              <p class="panel-kicker">Command outcome</p>
              <h4 id="intervention-outcome-title"></h4>
            </div>
            <span id="intervention-outcome-badge" class="badge badge-neutral"></span>
          </div>
          <p id="intervention-outcome-target"></p>
          <p id="intervention-outcome-detail"></p>
          <dl id="intervention-outcome-evidence" class="intervention-outcome-evidence"></dl>
          <button type="button" id="intervention-outcome-dismiss" class="button button-secondary">Dismiss and inspect projection</button>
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
        "[data-intervention-kind]",
      );
      const kind = action?.dataset.interventionKind;
      if (
        kind === "cancel" ||
        kind === "rehide" ||
        kind === "reprice" ||
        kind === "move"
      ) {
        this.#callbacks.onReview(kind);
        return;
      }
      if (event.target.closest("#intervention-review-submit") !== null) {
        this.#callbacks.onSubmit();
        return;
      }
      if (event.target.closest("#intervention-review-cancel") !== null) {
        this.#callbacks.onCancelReview();
        return;
      }
      if (event.target.closest("#intervention-outcome-dismiss") !== null) {
        this.#callbacks.onDismissOutcome();
      }
    });

    requiredInput(this.#root, "#intervention-move-price").addEventListener(
      "input",
      (event) => {
        if (event.currentTarget instanceof HTMLInputElement) {
          this.#callbacks.onMoveDraftChange(
            "newLimitPrice",
            event.currentTarget.value,
          );
        }
      },
    );
    requiredInput(this.#root, "#intervention-move-notes").addEventListener(
      "input",
      (event) => {
        if (event.currentTarget instanceof HTMLInputElement) {
          this.#callbacks.onMoveDraftChange("notes", event.currentTarget.value);
        }
      },
    );
    requiredSelect(this.#root, "#intervention-move-reason").addEventListener(
      "change",
      (event) => {
        if (event.currentTarget instanceof HTMLSelectElement) {
          this.#callbacks.onMoveDraftChange("reason", event.currentTarget.value);
        }
      },
    );
  }

  #renderReview(state: StrategyInterventionState): void {
    const panel = requiredElement(this.#root, "#intervention-review");
    const review = state.review;
    panel.hidden = review === null || state.phase === "outcome";
    if (review === null || state.phase === "outcome") {
      return;
    }

    setText(
      this.#root,
      "#intervention-review-title",
      REVIEW_LABELS[review.kind],
    );
    setText(
      this.#root,
      "#intervention-review-product",
      `${review.target.productId} · ${review.target.side}`,
    );
    setText(
      this.#root,
      "#intervention-review-id",
      review.target.clientOrderId,
    );
    setText(
      this.#root,
      "#intervention-review-state",
      `${review.target.status} · current limit ${formatPrice(review.target.limitPrice)} · executed ${review.target.executedSize}`,
    );
    setText(
      this.#root,
      "#intervention-review-request",
      review.kind === "move"
        ? `Move to ${formatPrice(review.request.new_limit_price)} · ${
            MOVE_REASON_LABELS[review.request.reason ?? "manual_user_move"]
          }${
            review.request.notes == null ? "" : " with operator notes"
          }`
        : ACTION_LABELS[review.kind],
    );
    setText(
      this.#root,
      "#intervention-review-warning",
      review.warning,
    );

    const submit = requiredButton(this.#root, "#intervention-review-submit");
    const gate = state.availability[review.kind];
    submit.disabled = state.phase === "submitting" || !gate.enabled;
    submit.title = gate.reason;
    submit.textContent =
      state.phase === "submitting"
        ? "Sending…"
        : state.outcome?.retryExactReview === true
          ? "Send exact reviewed action"
          : `Confirm ${ACTION_LABELS[review.kind].toLowerCase()}`;
    requiredButton(this.#root, "#intervention-review-cancel").disabled =
      state.phase === "submitting";
    setText(
      this.#root,
      "#intervention-review-status",
      state.phase === "submitting" ? "Sending" : "Review required",
    );
  }

  #renderOutcome(state: StrategyInterventionState): void {
    const panel = requiredElement(this.#root, "#intervention-outcome");
    const outcome = state.outcome;
    panel.hidden = outcome === null;
    if (outcome === null) {
      return;
    }
    setText(this.#root, "#intervention-outcome-title", outcome.title);
    setText(this.#root, "#intervention-outcome-detail", outcome.detail);
    setText(
      this.#root,
      "#intervention-outcome-target",
      state.review === null
        ? ""
        : `Reviewed target: ${state.review.target.clientOrderId}`,
    );
    const badge = requiredElement(this.#root, "#intervention-outcome-badge");
    badge.className = `badge badge-${outcomeTone(outcome.kind)}`;
    badge.textContent = outcome.kind.replaceAll("_", " ");

    const evidence = requiredElement(
      this.#root,
      "#intervention-outcome-evidence",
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
    requiredButton(this.#root, "#intervention-outcome-dismiss").hidden =
      state.phase !== "outcome";
  }
}
