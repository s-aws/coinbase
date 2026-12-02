import {
  CLEAR_ALL_CONFIRMATION,
  type CleanupOrderSnapshot,
  type StrategyCleanupState,
} from "./strategy-cleanup";

export interface StrategyCleanupViewCallbacks {
  readonly onReview: () => void;
  readonly onConfirmationChange: (value: string) => void;
  readonly onSubmit: () => void;
  readonly onCancelReview: () => void;
  readonly onDismissOutcome: () => void;
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Strategy cleanup element is missing: ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Strategy cleanup button is missing: ${selector}`);
  }
  return node;
}

function requiredInput(root: ParentNode, selector: string): HTMLInputElement {
  const node = root.querySelector<HTMLInputElement>(selector);
  if (node === null) {
    throw new Error(`Strategy cleanup input is missing: ${selector}`);
  }
  return node;
}

function setText(root: ParentNode, selector: string, value: string): void {
  requiredElement(root, selector).textContent = value;
}

function appendFact(parent: HTMLElement, label: string, value: string): void {
  const wrapper = document.createElement("div");
  const term = document.createElement("dt");
  const detail = document.createElement("dd");
  term.textContent = label;
  detail.textContent = value;
  wrapper.append(term, detail);
  parent.append(wrapper);
}

function formatTimestamp(value: string | null): string {
  if (value === null) {
    return "None";
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(date);
}

function formatNumber(value: number | null): string {
  return value === null
    ? "—"
    : new Intl.NumberFormat(undefined, { maximumFractionDigits: 8 }).format(
        value,
      );
}

function orderSecondaryEvidence(order: CleanupOrderSnapshot): string {
  const evidence = [
    `Total ${formatNumber(order.totalSize)}`,
    `Revealed ${formatNumber(order.revealedSize)}`,
    `Remaining ${formatNumber(order.remainingSize)}`,
    `Executed ${formatNumber(order.executedSize)}`,
  ];
  return evidence.join(" · ");
}

function outcomeTone(kind: string): string {
  switch (kind) {
    case "succeeded":
      return "positive";
    case "not_sent":
      return "warning";
    case "blocked":
    case "rejected":
    case "unknown":
      return "critical";
    default:
      return "neutral";
  }
}

export class StrategyCleanupView {
  readonly #root: HTMLElement;
  readonly #callbacks: StrategyCleanupViewCallbacks;

  public constructor(
    root: HTMLElement,
    callbacks: StrategyCleanupViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: StrategyCleanupState): void {
    const projectedCount =
      state.context.stealth === null
        ? null
        : Object.keys(state.context.stealth.orders).length;
    setText(
      this.#root,
      "#cleanup-live-count",
      projectedCount === null
        ? "Waiting for projection"
        : `${projectedCount} projected logical ${projectedCount === 1 ? "order" : "orders"}`,
    );
    setText(
      this.#root,
      "#cleanup-runtime-evidence",
      state.context.runtime === null
        ? "No authoritative runtime projection yet."
        : `${state.context.runtime.engine_state} · ${state.context.runtime.is_admitting ? "admission open" : "admission closed"} · ${state.context.runtime.total_inflight} in flight`,
    );
    setText(
      this.#root,
      "#cleanup-lifecycle-evidence",
      state.context.runtime === null
        ? "Lifecycle evidence unavailable."
        : `${state.context.runtime.lifecycle_delivery.total_undelivered} undelivered · ${state.context.runtime.lifecycle_delivery.quarantines.length} quarantined · ${state.context.runtime.lifecycle_delivery.storage_available ? "storage available" : "storage unavailable"}`,
    );

    const locked = state.phase !== "idle";
    const reviewButton = requiredButton(this.#root, "#cleanup-review-button");
    reviewButton.disabled = locked || !state.availability.enabled;
    reviewButton.title = state.availability.reason;
    setText(this.#root, "#cleanup-availability", state.availability.reason);

    const validation = requiredElement(this.#root, "#cleanup-validation");
    validation.hidden = state.validationError === null;
    validation.textContent = state.validationError ?? "";

    this.#renderReview(state);
    this.#renderOutcome(state);
  }

  #mount(): void {
    this.#root.innerHTML = `
      <section class="cleanup-card" aria-labelledby="cleanup-heading">
        <div class="cleanup-heading-row">
          <div>
            <p class="panel-kicker">Destructive global boundary</p>
            <h2 id="cleanup-heading">Clear all stealth strategies</h2>
            <p>Stops projected stealth automation, requests canonical exchange cancellation, then deletes operational rows only if every server guard passes.</p>
          </div>
          <span class="badge badge-critical">No automatic replay</span>
        </div>

        <div class="cleanup-live-grid" aria-label="Current cleanup evidence">
          <div><span>Scope</span><strong id="cleanup-live-count">Waiting for projection</strong></div>
          <div><span>Runtime</span><strong id="cleanup-runtime-evidence">No authoritative runtime projection yet.</strong></div>
          <div><span>Lifecycle</span><strong id="cleanup-lifecycle-evidence">Lifecycle evidence unavailable.</strong></div>
        </div>

        <div class="cleanup-entry-actions">
          <button type="button" id="cleanup-review-button" class="button button-danger">Review Clear All</button>
          <small id="cleanup-availability"></small>
        </div>

        <p id="cleanup-validation" class="intervention-validation" role="alert" hidden></p>

        <section id="cleanup-review" class="intervention-review cleanup-review" aria-live="polite" hidden>
          <div class="intervention-review-heading">
            <div><p class="panel-kicker">Immutable destructive review</p><h4>Exact affected-order and runtime evidence</h4></div>
            <span id="cleanup-review-status" class="badge badge-critical">Review required</span>
          </div>
          <dl id="cleanup-review-facts" class="intervention-review-facts"></dl>
          <div id="cleanup-warnings" class="cleanup-warnings"></div>

          <div class="cleanup-order-heading">
            <div><p class="panel-kicker">Frozen logical identities</p><h5>Every projected client_order_id</h5></div>
            <span id="cleanup-order-count" class="subtle-count"></span>
          </div>
          <div id="cleanup-order-list" class="cleanup-order-list"></div>

          <label class="cleanup-confirmation" for="cleanup-confirmation-input">
            <span>Type <strong>${CLEAR_ALL_CONFIRMATION}</strong> exactly</span>
            <input id="cleanup-confirmation-input" type="text" autocomplete="off" spellcheck="false" />
          </label>
          <div class="intervention-review-buttons">
            <button type="button" id="cleanup-review-cancel" class="button button-secondary">Back</button>
            <button type="button" id="cleanup-review-submit" class="button button-danger">Confirm Clear All</button>
          </div>
        </section>

        <section id="cleanup-outcome" class="intervention-outcome" aria-live="assertive" hidden>
          <div class="intervention-outcome-heading">
            <div><p class="panel-kicker">Clear All outcome</p><h4 id="cleanup-outcome-title"></h4></div>
            <span id="cleanup-outcome-badge" class="badge badge-neutral"></span>
          </div>
          <p id="cleanup-outcome-detail" class="cleanup-outcome-detail"></p>
          <dl id="cleanup-outcome-evidence" class="intervention-outcome-evidence"></dl>
          <button type="button" id="cleanup-outcome-dismiss" class="button button-secondary">Dismiss and inspect projections</button>
        </section>
      </section>
    `;
  }

  #bindEvents(): void {
    this.#root.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) {
        return;
      }
      if (event.target.closest("#cleanup-review-button") !== null) {
        this.#callbacks.onReview();
        return;
      }
      if (event.target.closest("#cleanup-review-submit") !== null) {
        this.#callbacks.onSubmit();
        return;
      }
      if (event.target.closest("#cleanup-review-cancel") !== null) {
        this.#callbacks.onCancelReview();
        return;
      }
      if (event.target.closest("#cleanup-outcome-dismiss") !== null) {
        this.#callbacks.onDismissOutcome();
      }
    });
    this.#root.addEventListener("input", (event) => {
      if (
        event.target instanceof HTMLInputElement &&
        event.target.id === "cleanup-confirmation-input"
      ) {
        this.#callbacks.onConfirmationChange(event.target.value);
      }
    });
  }

  #renderReview(state: StrategyCleanupState): void {
    const panel = requiredElement(this.#root, "#cleanup-review");
    const review = state.review;
    panel.hidden = review === null || state.phase === "outcome";
    if (review === null || state.phase === "outcome") {
      return;
    }

    const facts = requiredElement(this.#root, "#cleanup-review-facts");
    facts.replaceChildren();
    appendFact(facts, "Projected rows", String(review.orders.length));
    appendFact(
      facts,
      "Strategy families",
      `${review.rootCount} roots · ${review.childCount} children`,
    );
    appendFact(
      facts,
      "Operational state",
      `${review.nonterminalCount} nonterminal · ${review.unresolvedExposureCount} with unresolved placement/cancel evidence`,
    );
    appendFact(
      facts,
      "Runtime boundary",
      `${review.runtime.engineState} · ${review.runtime.isAdmitting ? "admission open" : "admission closed"} · ${review.runtime.totalInflight} in flight`,
    );
    appendFact(
      facts,
      "Runtime flags",
      `${review.runtime.isStopping ? "stop in progress" : "not stopping"} · ${review.runtime.startupPausePending ? "startup pause pending" : "no startup pause latch"}`,
    );
    appendFact(
      facts,
      "In-flight categories",
      review.runtime.inflight.length === 0
        ? "None"
        : review.runtime.inflight
            .map((item) => `${item.label}: ${item.count}`)
            .join(" · "),
    );
    appendFact(
      facts,
      "Lifecycle delivery",
      `${review.lifecycle.totalUndelivered} undelivered · ${review.lifecycle.quarantines.length} quarantined`,
    );
    appendFact(
      facts,
      "Lifecycle boundary",
      `${review.lifecycle.workerRunning ? "worker running" : "worker stopped"} · ${review.lifecycle.storageAvailable ? "storage available" : "storage unavailable"}`,
    );
    appendFact(
      facts,
      "Lifecycle status counts",
      `pending ${review.lifecycle.statusCounts.pending} · leased ${review.lifecycle.statusCounts.leased} · retry ${review.lifecycle.statusCounts.retry} · delivered ${review.lifecycle.statusCounts.delivered} · quarantined ${review.lifecycle.statusCounts.quarantined}`,
    );
    appendFact(
      facts,
      "Quarantine identities",
      review.lifecycle.quarantines.length === 0
        ? "None"
        : review.lifecycle.quarantines
            .map((item) => `${item.eventId} → ${item.clientOrderId}`)
            .join(" · "),
    );
    appendFact(
      facts,
      "Oldest undelivered",
      formatTimestamp(review.lifecycle.oldestUndeliveredAt),
    );
    appendFact(
      facts,
      "Lifecycle last error",
      review.lifecycle.lastError ?? "None",
    );

    const warnings = requiredElement(this.#root, "#cleanup-warnings");
    warnings.replaceChildren();
    for (const warning of review.warnings) {
      const paragraph = document.createElement("p");
      paragraph.textContent = warning;
      warnings.append(paragraph);
    }

    setText(
      this.#root,
      "#cleanup-order-count",
      `${review.orders.length} frozen`,
    );
    const orders = requiredElement(this.#root, "#cleanup-order-list");
    orders.replaceChildren();
    if (review.orders.length === 0) {
      const empty = document.createElement("p");
      empty.className = "cleanup-order-empty";
      empty.textContent = "The authoritative projection contains no logical orders.";
      orders.append(empty);
    } else {
      for (const order of review.orders) {
        orders.append(this.#orderRow(order));
      }
    }

    const confirmation = requiredInput(
      this.#root,
      "#cleanup-confirmation-input",
    );
    confirmation.value = state.confirmation;
    confirmation.disabled = state.phase === "submitting";

    const submit = requiredButton(this.#root, "#cleanup-review-submit");
    submit.disabled =
      state.phase === "submitting" ||
      !state.availability.enabled ||
      state.confirmation !== CLEAR_ALL_CONFIRMATION;
    submit.title =
      state.confirmation === CLEAR_ALL_CONFIRMATION
        ? state.availability.reason
        : `Type ${CLEAR_ALL_CONFIRMATION} exactly.`;
    submit.textContent =
      state.phase === "submitting"
        ? "Sending…"
        : state.outcome?.retryExactReview === true
          ? "Send exact reviewed Clear All"
          : "Confirm Clear All";
    requiredButton(this.#root, "#cleanup-review-cancel").disabled =
      state.phase === "submitting";
    setText(
      this.#root,
      "#cleanup-review-status",
      state.phase === "submitting" ? "Sending" : "Review required",
    );
  }

  #orderRow(order: CleanupOrderSnapshot): HTMLElement {
    const row = document.createElement("article");
    row.className = "cleanup-order-row";
    const heading = document.createElement("div");
    heading.className = "cleanup-order-identity";
    const id = document.createElement("code");
    id.textContent = order.clientOrderId;
    const relationship = document.createElement("span");
    relationship.textContent =
      order.parentClientOrderId === null
        ? "Root strategy"
        : `Child of ${order.parentClientOrderId}`;
    heading.append(id, relationship);

    const primary = document.createElement("p");
    primary.textContent = `${order.productId} · ${order.side} · ${order.status}`;
    const sizes = document.createElement("p");
    sizes.textContent = orderSecondaryEvidence(order);
    const placement = document.createElement("p");
    placement.textContent = `Placement client ID: ${order.activePlacementClientOrderId ?? "None"} · Exchange order ID (venue evidence): ${order.activeExchangeOrderId ?? "None"}`;
    const cancellation = document.createElement("p");
    cancellation.textContent = `Operator cancel requested: ${formatTimestamp(order.operatorCancelRequestedAt)} · Pending rearm: ${order.hasPendingRearm ? "Yes" : "No"} · Unresolved exposure: ${order.unresolvedExposure ? "Yes" : "No"}`;
    row.append(heading, primary, sizes, placement, cancellation);
    return row;
  }

  #renderOutcome(state: StrategyCleanupState): void {
    const panel = requiredElement(this.#root, "#cleanup-outcome");
    const outcome = state.outcome;
    panel.hidden = outcome === null;
    if (outcome === null) {
      return;
    }
    setText(this.#root, "#cleanup-outcome-title", outcome.title);
    setText(this.#root, "#cleanup-outcome-detail", outcome.detail);
    const badge = requiredElement(this.#root, "#cleanup-outcome-badge");
    badge.className = `badge badge-${outcomeTone(outcome.kind)}`;
    badge.textContent = outcome.kind.replaceAll("_", " ");
    const evidence = requiredElement(
      this.#root,
      "#cleanup-outcome-evidence",
    );
    evidence.replaceChildren();
    for (const item of outcome.evidence) {
      appendFact(evidence, item.label, item.value);
    }
    requiredButton(this.#root, "#cleanup-outcome-dismiss").hidden =
      state.phase !== "outcome";
  }
}
