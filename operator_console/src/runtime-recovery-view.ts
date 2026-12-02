import type {
  RuntimeRecoveryReview,
  RuntimeRecoveryState,
} from "./runtime-recovery";

export interface RuntimeRecoveryViewCallbacks {
  readonly onReviewResume: () => void;
  readonly onReviewRequeue: (eventId: string) => void;
  readonly onSubmit: () => void;
  readonly onCancelReview: () => void;
  readonly onDismissOutcome: () => void;
}

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Runtime recovery element is missing: ${selector}`);
  }
  return node;
}

function requiredButton(
  root: ParentNode,
  selector: string,
): HTMLButtonElement {
  const node = root.querySelector<HTMLButtonElement>(selector);
  if (node === null) {
    throw new Error(`Runtime recovery button is missing: ${selector}`);
  }
  return node;
}

function setText(root: ParentNode, selector: string, value: string): void {
  requiredElement(root, selector).textContent = value;
}

function formatTimestamp(value: string | null): string {
  if (value === null) {
    return "Not available";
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

function appendFact(
  parent: HTMLElement,
  label: string,
  value: string,
): void {
  const wrapper = document.createElement("div");
  const term = document.createElement("dt");
  const detail = document.createElement("dd");
  term.textContent = label;
  detail.textContent = value;
  wrapper.append(term, detail);
  parent.append(wrapper);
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

function reviewTitle(review: RuntimeRecoveryReview): string {
  return review.kind === "resume"
    ? "Open global execution admission"
    : "Requeue one exact lifecycle event";
}

export class RuntimeRecoveryView {
  readonly #root: HTMLElement;
  readonly #callbacks: RuntimeRecoveryViewCallbacks;

  public constructor(
    root: HTMLElement,
    callbacks: RuntimeRecoveryViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: RuntimeRecoveryState): void {
    const runtime = state.context.runtime;
    setText(
      this.#root,
      "#recovery-runtime-state",
      runtime?.engine_state ?? "Waiting",
    );
    setText(
      this.#root,
      "#recovery-runtime-evidence",
      runtime === null
        ? "No authoritative runtime projection yet."
        : `${runtime.is_admitting ? "Admission open" : "Admission closed"} · ${runtime.total_inflight} in flight`,
    );

    const locked = state.phase !== "idle";
    const resume = requiredButton(this.#root, "#recovery-review-resume");
    resume.disabled = locked || !state.availability.resume.enabled;
    resume.title = state.availability.resume.reason;
    setText(
      this.#root,
      "#recovery-resume-reason",
      state.availability.resume.reason,
    );

    const quarantines = requiredElement(
      this.#root,
      "#recovery-quarantine-list",
    );
    quarantines.replaceChildren();
    const projected = runtime?.lifecycle_delivery.quarantines ?? [];
    if (projected.length === 0) {
      const empty = document.createElement("div");
      empty.className = "recovery-empty";
      const title = document.createElement("strong");
      title.textContent = "No bounded quarantines";
      const detail = document.createElement("p");
      detail.textContent = state.availability.requeue.reason;
      empty.append(title, detail);
      quarantines.append(empty);
    } else {
      for (const quarantine of projected) {
        const row = document.createElement("article");
        row.className = "recovery-quarantine-row";
        const identity = document.createElement("div");
        identity.className = "recovery-quarantine-identity";
        const eventLabel = document.createElement("span");
        eventLabel.textContent = "Event ID";
        const eventId = document.createElement("code");
        eventId.textContent = quarantine.event_id;
        const clientLabel = document.createElement("span");
        clientLabel.textContent = "Logical client_order_id";
        const clientId = document.createElement("code");
        clientId.textContent = quarantine.client_order_id;
        identity.append(eventLabel, eventId, clientLabel, clientId);

        const evidence = document.createElement("div");
        evidence.className = "recovery-quarantine-evidence";
        const attempts = document.createElement("span");
        attempts.textContent = `${quarantine.attempt_count} attempts`;
        const timestamp = document.createElement("span");
        timestamp.textContent = formatTimestamp(quarantine.quarantined_at);
        const error = document.createElement("p");
        error.textContent = quarantine.last_error ?? "No last-error detail";
        evidence.append(attempts, timestamp, error);

        const button = document.createElement("button");
        button.type = "button";
        button.className = "button button-warning";
        button.dataset.recoveryRequeue = quarantine.event_id;
        button.textContent = "Review requeue";
        button.disabled = locked || !state.availability.requeue.enabled;
        button.title = state.availability.requeue.reason;
        row.append(identity, evidence, button);
        quarantines.append(row);
      }
    }

    const validation = requiredElement(this.#root, "#recovery-validation");
    validation.hidden = state.validationError === null;
    validation.textContent = state.validationError ?? "";
    this.#renderReview(state);
    this.#renderOutcome(state);
  }

  #mount(): void {
    this.#root.innerHTML = `
      <section class="recovery-card" aria-labelledby="recovery-heading">
        <div class="recovery-heading-row">
          <div>
            <p class="panel-kicker">Explicit recovery boundary</p>
            <h2 id="recovery-heading">Reviewed runtime recovery</h2>
            <p>Resume and lifecycle requeue are independent commands. Neither is sent until its frozen evidence is reviewed again here.</p>
          </div>
          <span class="badge badge-warning">No automatic replay</span>
        </div>

        <div class="recovery-command-grid">
          <section class="recovery-command" aria-labelledby="recovery-resume-heading">
            <div class="recovery-command-heading">
              <div>
                <p class="panel-kicker">Global admission</p>
                <h3 id="recovery-resume-heading">Resume runtime</h3>
              </div>
              <span id="recovery-runtime-state" class="badge badge-neutral">Waiting</span>
            </div>
            <p id="recovery-runtime-evidence">No authoritative runtime projection yet.</p>
            <button type="button" id="recovery-review-resume" class="button button-warning">Review Resume</button>
            <small id="recovery-resume-reason"></small>
          </section>

          <section class="recovery-command recovery-quarantine-command" aria-labelledby="recovery-requeue-heading">
            <div class="recovery-command-heading">
              <div>
                <p class="panel-kicker">Durable delivery only</p>
                <h3 id="recovery-requeue-heading">Lifecycle quarantines</h3>
              </div>
              <span class="badge badge-neutral">Exact event_id</span>
            </div>
            <div id="recovery-quarantine-list" class="recovery-quarantine-list"></div>
          </section>
        </div>

        <p id="recovery-validation" class="intervention-validation" role="alert" hidden></p>

        <section id="recovery-review" class="intervention-review" aria-live="polite" hidden>
          <div class="intervention-review-heading">
            <div><p class="panel-kicker">Immutable review</p><h4 id="recovery-review-title"></h4></div>
            <span id="recovery-review-status" class="badge badge-warning">Review required</span>
          </div>
          <dl id="recovery-review-evidence" class="intervention-review-facts"></dl>
          <p id="recovery-review-warning" class="intervention-warning"></p>
          <div class="intervention-review-buttons">
            <button type="button" id="recovery-review-cancel" class="button button-secondary">Back</button>
            <button type="button" id="recovery-review-submit" class="button button-warning">Confirm recovery command</button>
          </div>
        </section>

        <section id="recovery-outcome" class="intervention-outcome" aria-live="assertive" hidden>
          <div class="intervention-outcome-heading">
            <div><p class="panel-kicker">Recovery outcome</p><h4 id="recovery-outcome-title"></h4></div>
            <span id="recovery-outcome-badge" class="badge badge-neutral"></span>
          </div>
          <p id="recovery-outcome-detail"></p>
          <dl id="recovery-outcome-evidence" class="intervention-outcome-evidence"></dl>
          <button type="button" id="recovery-outcome-dismiss" class="button button-secondary">Dismiss and inspect projection</button>
        </section>
      </section>
    `;
  }

  #bindEvents(): void {
    this.#root.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) {
        return;
      }
      if (event.target.closest("#recovery-review-resume") !== null) {
        this.#callbacks.onReviewResume();
        return;
      }
      const requeue = event.target.closest<HTMLButtonElement>(
        "[data-recovery-requeue]",
      );
      if (requeue?.dataset.recoveryRequeue !== undefined) {
        this.#callbacks.onReviewRequeue(requeue.dataset.recoveryRequeue);
        return;
      }
      if (event.target.closest("#recovery-review-submit") !== null) {
        this.#callbacks.onSubmit();
        return;
      }
      if (event.target.closest("#recovery-review-cancel") !== null) {
        this.#callbacks.onCancelReview();
        return;
      }
      if (event.target.closest("#recovery-outcome-dismiss") !== null) {
        this.#callbacks.onDismissOutcome();
      }
    });
  }

  #renderReview(state: RuntimeRecoveryState): void {
    const panel = requiredElement(this.#root, "#recovery-review");
    const review = state.review;
    panel.hidden = review === null || state.phase === "outcome";
    if (review === null || state.phase === "outcome") {
      return;
    }
    setText(this.#root, "#recovery-review-title", reviewTitle(review));
    setText(this.#root, "#recovery-review-warning", review.warning);
    const evidence = requiredElement(
      this.#root,
      "#recovery-review-evidence",
    );
    evidence.replaceChildren();
    if (review.kind === "resume") {
      appendFact(evidence, "Engine state", review.snapshot.engineState);
      appendFact(
        evidence,
        "Admission",
        review.snapshot.isAdmitting ? "Open" : "Closed",
      );
      appendFact(
        evidence,
        "In-flight work",
        String(review.snapshot.totalInflight),
      );
      appendFact(
        evidence,
        "Startup pause pending",
        review.snapshot.startupPausePending ? "Yes" : "No",
      );
      appendFact(
        evidence,
        "Lifecycle delivery",
        `${review.snapshot.lifecycleUndelivered} undelivered · ${review.snapshot.lifecycleQuarantines} quarantined`,
      );
      appendFact(
        evidence,
        "Lifecycle boundary",
        `${review.snapshot.lifecycleWorkerRunning ? "worker running" : "worker stopped"} · ${review.snapshot.lifecycleStorageAvailable ? "storage available" : "storage unavailable"}`,
      );
    } else {
      appendFact(evidence, "Event ID", review.target.eventId);
      appendFact(
        evidence,
        "Logical client_order_id",
        review.target.clientOrderId,
      );
      appendFact(
        evidence,
        "Attempt count",
        String(review.target.attemptCount),
      );
      appendFact(
        evidence,
        "Quarantined at",
        formatTimestamp(review.target.quarantinedAt),
      );
      appendFact(
        evidence,
        "Last error",
        review.target.lastError ?? "No last-error detail",
      );
      appendFact(evidence, "Exact request", review.request.event_id);
    }

    const gate = state.availability[review.kind];
    const submit = requiredButton(this.#root, "#recovery-review-submit");
    submit.disabled = state.phase === "submitting" || !gate.enabled;
    submit.title = gate.reason;
    submit.textContent =
      state.phase === "submitting"
        ? "Sending…"
        : state.outcome?.retryExactReview === true
          ? "Send exact reviewed command"
          : review.kind === "resume"
            ? "Confirm Resume"
            : "Confirm exact requeue";
    requiredButton(this.#root, "#recovery-review-cancel").disabled =
      state.phase === "submitting";
    setText(
      this.#root,
      "#recovery-review-status",
      state.phase === "submitting" ? "Sending" : "Review required",
    );
  }

  #renderOutcome(state: RuntimeRecoveryState): void {
    const panel = requiredElement(this.#root, "#recovery-outcome");
    const outcome = state.outcome;
    panel.hidden = outcome === null;
    if (outcome === null) {
      return;
    }
    setText(this.#root, "#recovery-outcome-title", outcome.title);
    setText(this.#root, "#recovery-outcome-detail", outcome.detail);
    const badge = requiredElement(this.#root, "#recovery-outcome-badge");
    badge.className = `badge badge-${outcomeTone(outcome.kind)}`;
    badge.textContent = outcome.kind.replaceAll("_", " ");
    const evidence = requiredElement(
      this.#root,
      "#recovery-outcome-evidence",
    );
    evidence.replaceChildren();
    for (const item of outcome.evidence) {
      appendFact(evidence, item.label, item.value);
    }
    requiredButton(this.#root, "#recovery-outcome-dismiss").hidden =
      state.phase !== "outcome";
  }
}
