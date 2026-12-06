import type {
  AnchorRepricingPolicy,
  RevealCondition,
} from "./protocol/generated/operator-api";
import {
  composerSubmissionBlockedReason,
  createDefaultComposerDraft,
  type ComposerOutcome,
  type ReviewedComposerSubmission,
  type StrategyComposerDraft,
  type StrategyComposerState,
} from "./strategy-composer";

export interface StrategyComposerViewCallbacks {
  readonly onFieldChange: (
    field: keyof StrategyComposerDraft,
    value: string | boolean,
  ) => void;
  readonly onReview: () => void;
  readonly onSubmit: () => void;
  readonly onResume: () => void;
  readonly onEdit: () => void;
  readonly onStartNew: () => void;
}

type ComposerControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

const DRAFT_FIELDS = new Set<keyof StrategyComposerDraft>(
  Object.keys(createDefaultComposerDraft()) as (keyof StrategyComposerDraft)[],
);

function requiredElement(root: ParentNode, selector: string): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Strategy composer element is missing: ${selector}`);
  }
  return node;
}

function element<K extends keyof HTMLElementTagNameMap>(
  tagName: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tagName);
  if (className !== undefined) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

function setHidden(root: ParentNode, selector: string, hidden: boolean): void {
  requiredElement(root, selector).hidden = hidden;
}

function formatNumber(value: number): string {
  return new Intl.NumberFormat(undefined, {
    maximumFractionDigits: Math.abs(value) < 0.01 ? 10 : 8,
  }).format(value);
}

function movementSummary(value: number, type: "P" | "A"): string {
  return type === "P"
    ? `${formatNumber(value * 100)}% (fraction ${formatNumber(value)})`
    : `${formatNumber(value)} quote units`;
}

function shortId(value: string): string {
  return value.length > 22 ? `${value.slice(0, 10)}…${value.slice(-8)}` : value;
}

function field(
  label: string,
  control: string,
  hint?: string,
  extraClass = "",
): string {
  return `
    <label class="composer-field ${extraClass}">
      <span>${label}</span>
      ${control}
      ${hint === undefined ? "" : `<small>${hint}</small>`}
    </label>
  `;
}

function checkbox(fieldName: keyof StrategyComposerDraft, label: string): string {
  return `
    <label class="composer-checkbox">
      <input type="checkbox" data-composer-field="${fieldName}" />
      <span>${label}</span>
    </label>
  `;
}

function conditionSummary(condition: RevealCondition): string {
  switch (condition.type) {
    case "price":
      return `${condition.direction} ${formatNumber(condition.price_threshold)} after ${condition.hold_duration_seconds ?? 0}s hold`;
    case "time_delay":
      return `${condition.delay_seconds ?? 0}s delay with ${condition.jitter_seconds ?? 0}s jitter`;
    case "spread":
      return `spread at or below ${formatNumber(condition.max_spread)} after ${condition.hold_duration_seconds ?? 0}s hold`;
    case "cumulative_volume":
      return `cumulative volume on ${condition.product_id}`;
    case "product_ratio":
      return `${condition.product_a}/${condition.product_b} ratio`;
    case "composite":
      return `${condition.operator} composite (${condition.conditions.length} conditions)`;
  }
}

function anchorSummary(policy: AnchorRepricingPolicy | null | undefined): string {
  if (policy?.enabled !== true) {
    return "Disabled";
  }
  const distanceType = policy.distance_type ?? "P";
  const maximum =
    policy.max_distance === undefined
      ? ""
      : `, maximum ${movementSummary(policy.max_distance, distanceType)}`;
  return `${policy.reference_price_source ?? "midpoint"}, target ${movementSummary(policy.target_distance, distanceType)}${maximum}`;
}

function outcomeTitle(outcome: ComposerOutcome): string {
  switch (outcome.kind) {
    case "succeeded":
      return "Submission confirmed";
    case "partial":
      return "Span partially created";
    case "not_sent":
      return "Request not sent";
    case "rejected":
      return "Server rejected the request";
    case "unknown":
      return "Outcome unknown";
  }
}

function outcomeGuidance(outcome: ComposerOutcome): string {
  switch (outcome.kind) {
    case "succeeded":
      return "The correlated server response confirmed completion.";
    case "partial":
      return "Resume uses this exact reviewed payload and span ID. Existing rungs are not assigned new identities.";
    case "not_sent":
      return "No bytes were accepted by the operator socket. Retrying this exact reviewed request is safe once admission is available.";
    case "rejected":
      return `This is a definitive correlated rejection (RPC ${outcome.code}). Edit the request before another submission.`;
    case "unknown":
      return "Do not retry from this screen. Inspect Strategies using the reviewed client or span identities before deciding what to do next.";
  }
}

export class StrategyComposerView {
  readonly #root: HTMLElement;
  readonly #callbacks: StrategyComposerViewCallbacks;
  #renderedState: StrategyComposerState | null = null;

  public constructor(
    root: HTMLElement,
    callbacks: StrategyComposerViewCallbacks,
  ) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public render(state: StrategyComposerState): void {
    if (state === this.#renderedState) {
      return;
    }
    this.#renderProducts(state);
    this.#renderControls(state);
    this.#renderVisibility(state);
    this.#renderValidation(state);
    this.#renderReview(state);
    this.#renderedState = state;
  }

  #mount(): void {
    this.#root.innerHTML = `
      <div class="composer-layout">
        <section class="composer-editor" aria-labelledby="composer-form-title">
          <div class="composer-stage-strip" aria-label="Submission workflow">
            <span class="active"><b>1</b> Draft</span>
            <span><b>2</b> Review</span>
            <span><b>3</b> Submit</span>
          </div>

          <form id="strategy-composer-form" novalidate>
            <section class="composer-section">
              <div class="composer-section-heading">
                <div><p class="panel-kicker">Identity and placement</p><h2 id="composer-form-title">Build the logical order</h2></div>
                <div class="composer-mode-switch" aria-label="Composer mode">
                  <button type="button" data-composer-mode="single">Single</button>
                  <button type="button" data-composer-mode="span">Span</button>
                </div>
              </div>
              <div class="composer-field-grid three-columns">
                ${field("Product", '<select data-composer-field="productId" aria-label="Product"></select>')}
                ${field("Side", '<select data-composer-field="side"><option value="BUY">Buy</option><option value="SELL">Sell</option></select>')}
                ${field("Total size", '<input type="number" min="0" step="any" inputmode="decimal" data-composer-field="totalSize" placeholder="0.01" />')}
              </div>
              <div data-single-fields>
                <div class="composer-field-grid">
                  ${field("Limit price", '<input type="number" min="0" step="any" inputmode="decimal" data-composer-field="singleLimitPrice" placeholder="90000" />', "Requested limit before server normalization.")}
                </div>
              </div>
              <div data-span-fields hidden>
                <div class="composer-field-grid three-columns">
                  ${field("Start price", '<input type="number" min="0" step="any" inputmode="decimal" data-composer-field="spanStartPrice" placeholder="90000" />')}
                  ${field("Price step", '<input type="number" min="0" step="any" inputmode="decimal" data-composer-field="spanPriceStep" placeholder="100" />')}
                  ${field("Order count", '<input type="number" min="1" max="100" step="1" inputmode="numeric" data-composer-field="spanOrderCount" />')}
                  ${field("Size distribution", '<select data-composer-field="spanSizeDistribution"><option value="equal">Equal</option><option value="ascending">Ascending</option><option value="descending">Descending</option><option value="pyramid">Pyramid</option></select>')}
                  ${field("Creation mode", '<select data-composer-field="spanCreationMode"><option value="independent_parents">Independent parents</option><option value="parent_children">Parent with children</option></select>', "The server derives every rung identity from the reviewed span ID.")}
                </div>
              </div>
            </section>

            <section class="composer-section">
              <div class="composer-section-heading"><div><p class="panel-kicker">Reveal policy</p><h2>Choose when hidden size becomes eligible</h2></div></div>
              <div class="composer-field-grid three-columns">
                ${field("Condition", '<select data-composer-field="revealType"><option value="price">Price</option><option value="time_delay">Time delay</option><option value="spread">Spread</option></select>')}
                <div data-price-condition>
                  ${field("Price threshold", '<input type="number" min="0" step="any" inputmode="decimal" data-composer-field="priceThreshold" placeholder="89500" />')}
                </div>
                <div data-price-condition>
                  ${field("Direction", '<select data-composer-field="priceDirection"><option value="below">At or below</option><option value="above">At or above</option></select>')}
                </div>
                <div data-delay-condition hidden>
                  ${field("Delay seconds", '<input type="number" min="0" step="1" data-composer-field="delaySeconds" />')}
                </div>
                <div data-delay-condition hidden>
                  ${field("Jitter seconds", '<input type="number" min="0" step="1" data-composer-field="jitterSeconds" />')}
                </div>
                <div data-spread-condition hidden>
                  ${field("Maximum spread", '<input type="number" min="0" step="any" data-composer-field="maxSpread" placeholder="5" />')}
                </div>
                <div data-hold-condition>
                  ${field("Hold seconds", '<input type="number" min="0" step="1" data-composer-field="holdDurationSeconds" />')}
                </div>
              </div>
              <p class="composer-section-note">Historical cumulative-volume, product-ratio, composite, and adaptive policies remain decodable for projection and backup compatibility. New single, span, and import originations reject them.</p>
            </section>

            <section class="composer-section">
              <div class="composer-section-heading"><div><p class="panel-kicker">Execution behavior</p><h2>Set reveal and follow-up behavior</h2></div></div>
              <div class="composer-field-grid three-columns">
                ${field("Reveal sizing", '<select data-composer-field="sizingType"><option value="fixed">Fixed</option><option value="tranche">Tranche</option></select>', "Spans use fixed sizing; rung allocation is planned by the server.")}
                <div data-tranche-fields hidden>
                  ${field("Cumulative tranches", '<input type="text" data-composer-field="tranches" />', "Comma separated fractions ending at 1.")}
                </div>
                <div data-tranche-fields hidden class="composer-inline-checkbox">
                  ${checkbox("icebergMode", "Use iceberg tranche behavior")}
                </div>
                ${field("Reveal pricing", '<select data-composer-field="revealPricingPolicy"><option value="configured_limit">Configured limit</option><option value="top_of_book">Top of book</option><option value="midpoint">Midpoint</option></select>')}
                ${field("Follow-up direction", '<select data-composer-field="followUpRevealDirection"><option value="opposite">Opposite</option><option value="same">Same</option></select>')}
                ${field("Target movement", '<input type="number" min="0" step="any" data-composer-field="targetMovement" />', "Percentage values are fractions (0.002 = 0.2%); absolute values are quote units.")}
                ${field("Movement type", '<select data-composer-field="targetMovementType"><option value="P">Percentage</option><option value="A">Absolute</option></select>')}
                ${field("Maximum replacements", '<input type="number" min="0" step="1" data-composer-field="maxOrderReplacements" />')}
              </div>
              <div class="composer-checkbox-row">
                ${checkbox("enableHotpointReplication", "Enable hotpoint replication")}
              </div>
            </section>

            <section class="composer-section">
              <div class="composer-section-heading">
                <div><p class="panel-kicker">Anchor repricing</p><h2>Optional bounded anchor policy</h2></div>
                ${checkbox("anchorEnabled", "Enable anchor repricing")}
              </div>
              <div data-anchor-fields hidden>
                <div class="composer-field-grid three-columns">
                  ${field("Reference source", '<select data-composer-field="anchorReferencePriceSource"><option value="midpoint">Midpoint</option><option value="last_trade">Last trade</option><option value="top_of_book">Top of book</option></select>')}
                  ${field("Distance type", '<select data-composer-field="anchorDistanceType"><option value="P">Percentage</option><option value="A">Absolute</option></select>')}
                  ${field("Target distance", '<input type="number" min="0" step="any" data-composer-field="anchorTargetDistance" />', "Percentage values are fractions (0.01 = 1%); absolute values are quote units.")}
                  ${field("Maximum distance", '<input type="number" min="0" step="any" data-composer-field="anchorMaxDistance" />', "Uses the selected distance type: fraction or quote units.")}
                  ${field("Update mode", '<select data-composer-field="anchorUpdateMode"><option value="adaptive">Adaptive</option><option value="fixed">Fixed interval</option></select>')}
                  <div data-fixed-anchor-field hidden>
                    ${field("Fixed interval seconds", '<input type="number" min="1" step="1" data-composer-field="anchorFixedIntervalSeconds" />')}
                  </div>
                </div>
                <div class="composer-checkbox-row wrap">
                  ${checkbox("anchorAllowRevealedReprice", "Allow revealed repricing")}
                  ${checkbox("anchorPostOnlyRequired", "Require post-only")}
                  ${checkbox("anchorConvergeToTarget", "Converge to target")}
                  ${checkbox("anchorInheritToFollowUps", "Inherit to follow-ups")}
                  ${checkbox("anchorSlideMode", "Use slide mode")}
                </div>
                <details class="composer-advanced">
                  <summary>Advanced guardrails</summary>
                  <div class="composer-field-grid three-columns">
                    ${field("Minimum price change", '<input type="number" min="0" step="any" data-composer-field="anchorMinPriceChange" />', "Quote units.")}
                    ${field("Hysteresis (bps)", '<input type="number" min="0" step="any" data-composer-field="anchorHysteresisBps" />')}
                    ${field("Minimum interval (seconds)", '<input type="number" min="0" step="1" data-composer-field="anchorMinRepriceIntervalSeconds" />')}
                    ${field("Maximum reprices/hour", '<input type="number" min="1" step="1" data-composer-field="anchorMaxRepricesPerHour" />')}
                    ${field("Maximum step/reprice", '<input type="number" min="0" step="any" data-composer-field="anchorMaxStepPerReprice" />', "Quote units; used only when slide mode is enabled.")}
                    ${field("Volatility sensitivity", '<input type="number" min="0.1" max="2" step="any" data-composer-field="anchorVolatilitySensitivity" />')}
                    ${field("Maximum window (seconds)", '<input type="number" min="1" step="1" data-composer-field="anchorMaxRepriceWindowSeconds" />')}
                    ${field("Required minimum volume", '<input type="number" min="0" step="any" data-composer-field="anchorRequireMinimumVolume" />')}
                    ${field("Follow-up retreat distance", '<input type="number" min="0" step="any" data-composer-field="anchorFollowUpRetreatDistance" />', "Fraction of reference price (0.0005 = 0.05%).")}
                    ${field("Follow-up retreat jitter", '<input type="number" min="0" max="1" step="any" data-composer-field="anchorFollowUpRetreatJitter" />')}
                  </div>
                  <div class="composer-checkbox-row wrap">
                    ${checkbox("anchorEnableSpreadMonitoring", "Enable spread monitoring")}
                  </div>
                  <div data-anchor-spread-field hidden class="composer-field-grid">
                    ${field("Maximum spread (bps)", '<input type="number" min="0" step="any" data-composer-field="anchorMaxSpreadBps" />')}
                  </div>
                </details>
              </div>
            </section>

            <section class="composer-section">
              <div class="composer-section-heading"><div><p class="panel-kicker">Operator context</p><h2>Attach durable notes</h2></div></div>
              ${field("Notes", '<textarea rows="3" data-composer-field="notes" placeholder="Purpose, approval, or runbook reference"></textarea>')}
            </section>

            <div class="composer-validation" id="composer-validation" role="alert" hidden>
              <strong>Review these fields</strong>
              <ul id="composer-validation-list"></ul>
            </div>
            <div class="composer-form-actions">
              <span id="composer-review-help">Review freezes the exact request identity and values.</span>
              <button class="button button-primary" type="submit" id="composer-review-button">Review request</button>
            </div>
          </form>
        </section>

        <aside class="composer-review" aria-live="polite">
          <div id="composer-review-content"></div>
        </aside>
      </div>
    `;
  }

  #bindEvents(): void {
    this.#root.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) {
        return;
      }
      const modeButton = event.target.closest<HTMLButtonElement>(
        "[data-composer-mode]",
      );
      if (modeButton !== null) {
        const mode = modeButton.dataset.composerMode;
        if (mode === "single" || mode === "span") {
          this.#callbacks.onFieldChange("mode", mode);
        }
        return;
      }
      const actionButton = event.target.closest<HTMLButtonElement>(
        "[data-composer-action]",
      );
      switch (actionButton?.dataset.composerAction) {
        case "submit":
          this.#callbacks.onSubmit();
          return;
        case "resume":
          this.#callbacks.onResume();
          return;
        case "edit":
          this.#callbacks.onEdit();
          return;
        case "new":
          this.#callbacks.onStartNew();
          return;
      }
    });

    const updateField = (event: Event): void => {
      if (
        !(event.target instanceof HTMLInputElement) &&
        !(event.target instanceof HTMLSelectElement) &&
        !(event.target instanceof HTMLTextAreaElement)
      ) {
        return;
      }
      const rawField = event.target.dataset.composerField;
      if (rawField === undefined || !DRAFT_FIELDS.has(rawField as keyof StrategyComposerDraft)) {
        return;
      }
      const value =
        event.target instanceof HTMLInputElement && event.target.type === "checkbox"
          ? event.target.checked
          : event.target.value;
      this.#callbacks.onFieldChange(
        rawField as keyof StrategyComposerDraft,
        value,
      );
    };
    this.#root.addEventListener("input", updateField);
    this.#root.addEventListener("change", updateField);
    requiredElement(this.#root, "#strategy-composer-form").addEventListener(
      "submit",
      (event) => {
        event.preventDefault();
        this.#callbacks.onReview();
      },
    );
  }

  #renderProducts(state: StrategyComposerState): void {
    const select = this.#root.querySelector<HTMLSelectElement>(
      '[data-composer-field="productId"]',
    );
    if (select === null) {
      throw new Error("Strategy composer product selector is missing");
    }
    const currentOptions = [...select.options].map((option) => option.value);
    if (
      currentOptions.length !== state.environment.productIds.length ||
      currentOptions.some(
        (productId, index) => productId !== state.environment.productIds[index],
      )
    ) {
      select.replaceChildren();
      for (const productId of state.environment.productIds) {
        const option = element("option", undefined, productId);
        option.value = productId;
        select.append(option);
      }
    }
  }

  #renderControls(state: StrategyComposerState): void {
    const locked =
      state.review !== null ||
      state.phase === "planning" ||
      state.phase === "submitting";
    for (const control of this.#root.querySelectorAll<ComposerControl>(
      "[data-composer-field]",
    )) {
      const rawField = control.dataset.composerField;
      if (rawField === undefined || !DRAFT_FIELDS.has(rawField as keyof StrategyComposerDraft)) {
        continue;
      }
      const fieldName = rawField as keyof StrategyComposerDraft;
      const value = state.draft[fieldName];
      if (control instanceof HTMLInputElement && control.type === "checkbox") {
        control.checked = value === true;
      } else if (document.activeElement !== control && typeof value === "string") {
        control.value = value;
      }
      control.disabled = locked;
    }
    const sizing = this.#root.querySelector<HTMLSelectElement>(
      '[data-composer-field="sizingType"]',
    );
    if (sizing !== null) {
      sizing.disabled = locked || state.draft.mode === "span";
    }
    for (const button of this.#root.querySelectorAll<HTMLButtonElement>(
      "[data-composer-mode]",
    )) {
      button.classList.toggle(
        "active",
        button.dataset.composerMode === state.draft.mode,
      );
      button.disabled = locked;
    }
    const reviewButton = this.#root.querySelector<HTMLButtonElement>(
      "#composer-review-button",
    );
    if (reviewButton === null) {
      throw new Error("Strategy composer review button is missing");
    }
    reviewButton.hidden = state.review !== null;
    reviewButton.disabled =
      state.phase === "planning" ||
      state.phase === "submitting" ||
      state.environment.productIds.length === 0 ||
      (state.draft.mode === "span" && !state.environment.connectionReady);
    reviewButton.textContent =
      state.phase === "planning" ? "Planning span…" : "Review request";

    for (const step of this.#root.querySelectorAll<HTMLElement>(
      ".composer-stage-strip span",
    )) {
      step.classList.remove("active", "complete");
    }
    const steps = this.#root.querySelectorAll<HTMLElement>(
      ".composer-stage-strip span",
    );
    const activeStep =
      state.phase === "editing" || state.phase === "planning"
        ? 0
        : state.phase === "reviewed"
          ? 1
          : 2;
    steps.forEach((step, index) => {
      step.classList.toggle("active", index === activeStep);
      step.classList.toggle("complete", index < activeStep);
    });
  }

  #renderVisibility(state: StrategyComposerState): void {
    const draft = state.draft;
    setHidden(this.#root, "[data-single-fields]", draft.mode !== "single");
    setHidden(this.#root, "[data-span-fields]", draft.mode !== "span");
    for (const node of this.#root.querySelectorAll<HTMLElement>(
      "[data-price-condition]",
    )) {
      node.hidden = draft.revealType !== "price";
    }
    for (const node of this.#root.querySelectorAll<HTMLElement>(
      "[data-delay-condition]",
    )) {
      node.hidden = draft.revealType !== "time_delay";
    }
    for (const node of this.#root.querySelectorAll<HTMLElement>(
      "[data-spread-condition]",
    )) {
      node.hidden = draft.revealType !== "spread";
    }
    setHidden(
      this.#root,
      "[data-hold-condition]",
      draft.revealType === "time_delay",
    );
    for (const node of this.#root.querySelectorAll<HTMLElement>(
      "[data-tranche-fields]",
    )) {
      node.hidden = draft.mode === "span" || draft.sizingType !== "tranche";
    }
    setHidden(this.#root, "[data-anchor-fields]", !draft.anchorEnabled);
    setHidden(
      this.#root,
      "[data-fixed-anchor-field]",
      draft.anchorUpdateMode !== "fixed",
    );
    setHidden(
      this.#root,
      "[data-anchor-spread-field]",
      !draft.anchorEnableSpreadMonitoring,
    );
  }

  #renderValidation(state: StrategyComposerState): void {
    const wrapper = requiredElement(this.#root, "#composer-validation");
    const list = requiredElement(this.#root, "#composer-validation-list");
    list.replaceChildren();
    for (const fieldNode of this.#root.querySelectorAll<HTMLElement>(
      ".composer-field, .composer-checkbox",
    )) {
      fieldNode.classList.remove("field-invalid");
    }
    const messages = [
      ...state.validationErrors.map((error) => error.message),
      ...(state.reviewError === null ? [] : [state.reviewError]),
    ];
    for (const error of state.validationErrors) {
      const control = this.#root.querySelector<ComposerControl>(
        `[data-composer-field="${error.field}"]`,
      );
      control?.closest<HTMLElement>(".composer-field, .composer-checkbox")?.classList.add(
        "field-invalid",
      );
    }
    for (const message of messages) {
      list.append(element("li", undefined, message));
    }
    wrapper.hidden = messages.length === 0;
  }

  #renderReview(state: StrategyComposerState): void {
    const root = requiredElement(this.#root, "#composer-review-content");
    root.replaceChildren();
    if (state.phase === "planning") {
      const card = element("div", "composer-review-empty");
      card.append(
        element("span", "composer-review-mark", "⋯"),
        element("h2", undefined, "Planning the canonical span"),
        element(
          "p",
          undefined,
          "The server is validating product increments and deriving every rung. No order is being persisted.",
        ),
      );
      root.append(card);
      return;
    }
    if (state.review === null) {
      const card = element("div", "composer-review-empty");
      card.append(
        element("span", "composer-review-mark", "◇"),
        element("h2", undefined, "No reviewed request"),
        element(
          "p",
          undefined,
          "Complete the draft, then review it. Submission is impossible until an immutable snapshot exists.",
        ),
      );
      root.append(card);
      return;
    }

    root.append(this.#reviewHeader(state.review));
    if (state.review.mode === "single") {
      root.append(this.#singleReview(state.review));
    } else {
      root.append(this.#spanReview(state.review));
    }
    if (state.outcome !== null) {
      root.append(this.#outcomeCard(state.outcome));
    }
    root.append(this.#reviewActions(state));
  }

  #reviewHeader(review: ReviewedComposerSubmission): HTMLElement {
    const header = element("div", "composer-review-heading");
    const copy = element("div");
    copy.append(
      element("p", "panel-kicker", "Immutable review"),
      element(
        "h2",
        undefined,
        review.mode === "single" ? "Single logical order" : "Planned order span",
      ),
    );
    const identity =
      review.mode === "single"
        ? review.request.client_order_id
        : review.request.span_id;
    const code = element("code", "composer-review-id", shortId(identity));
    code.title = identity;
    header.append(copy, code);
    return header;
  }

  #singleReview(
    review: Extract<ReviewedComposerSubmission, { readonly mode: "single" }>,
  ): HTMLElement {
    const request = review.request;
    const wrapper = element("div", "composer-review-body");
    const facts = element("div", "composer-review-facts");
    const entries: readonly [string, string][] = [
      ["Product", request.product_id],
      ["Side", request.side],
      ["Total size", formatNumber(request.total_size)],
      ["Requested limit", formatNumber(request.limit_price)],
      ["Reveal", conditionSummary(request.reveal_condition)],
      ["Reveal pricing", request.reveal_pricing_policy ?? "configured_limit"],
      ["Sizing", request.sizing_strategy?.type ?? "fixed"],
      [
        "Target movement",
        movementSummary(
          request.target_movement ?? 0,
          request.target_movement_type ?? "P",
        ),
      ],
      ["Maximum replacements", String(request.max_order_replacements ?? 0)],
      ["Anchor", anchorSummary(request.anchor_repricing_policy)],
    ];
    for (const [label, value] of entries) {
      const item = element("div");
      item.append(element("span", undefined, label), element("strong", undefined, value));
      facts.append(item);
    }
    const note = element("p", "composer-requested-note");
    note.textContent =
      "Single-order values shown here are requested values. Product-grid normalization occurs at the server creation boundary.";
    wrapper.append(facts, note);
    return wrapper;
  }

  #spanReview(
    review: Extract<ReviewedComposerSubmission, { readonly mode: "span" }>,
  ): HTMLElement {
    const plan = review.plan;
    const request = review.request;
    const wrapper = element("div", "composer-review-body");
    const facts = element("div", "composer-review-facts");
    const entries: readonly [string, string][] = [
      ["Product", request.product_id],
      ["Side", request.side],
      [
        "Target movement",
        movementSummary(
          request.target_movement ?? 0,
          request.target_movement_type ?? "P",
        ),
      ],
      ["Maximum replacements", String(request.max_order_replacements ?? 0)],
      ["Anchor", anchorSummary(request.anchor_repricing_policy)],
    ];
    for (const [label, value] of entries) {
      const item = element("div");
      item.append(
        element("span", undefined, label),
        element("strong", undefined, value),
      );
      facts.append(item);
    }
    const summary = element("div", "composer-plan-summary");
    summary.append(
      this.#summaryMetric("Orders", String(plan.requested_count)),
      this.#summaryMetric("Requested", formatNumber(plan.requested_total_size)),
      this.#summaryMetric("Effective", formatNumber(plan.effective_total_size)),
    );
    const scroll = element("div", "table-scroll composer-plan-table");
    const table = element("table", "data-table");
    const head = element("thead");
    const headRow = element("tr");
    for (const heading of ["#", "Client ID", "Parent", "Size", "Price", "Reveal"]) {
      headRow.append(element("th", undefined, heading));
    }
    head.append(headRow);
    const body = element("tbody");
    for (const order of plan.orders) {
      const row = element("tr");
      const values = [
        String(order.index + 1),
        shortId(order.client_order_id),
        order.parent_order_id === null ? "Root" : shortId(order.parent_order_id),
        formatNumber(order.size),
        formatNumber(order.price),
        conditionSummary(order.reveal_condition),
      ];
      values.forEach((value, index) => {
        const cell = element("td", index === 1 || index === 2 ? "mono-cell" : undefined, value);
        row.append(cell);
      });
      body.append(row);
    }
    table.append(head, body);
    scroll.append(table);
    wrapper.append(facts, summary, scroll);
    return wrapper;
  }

  #summaryMetric(label: string, value: string): HTMLElement {
    const metric = element("div");
    metric.append(element("span", undefined, label), element("strong", undefined, value));
    return metric;
  }

  #outcomeCard(outcome: ComposerOutcome): HTMLElement {
    const card = element("section", `composer-outcome outcome-${outcome.kind}`);
    card.append(
      element("p", "panel-kicker", outcomeTitle(outcome)),
      element("strong", undefined, outcome.message),
      element("p", "composer-outcome-guidance", outcomeGuidance(outcome)),
    );
    if (outcome.kind === "partial") {
      const incomplete = outcome.result.span.orders.filter(
        (order) => order.status === "failed" || order.status === "not_attempted",
      );
      if (incomplete.length > 0) {
        const heading = element("strong", "composer-incomplete-heading", "Incomplete rungs");
        const scroll = element("div", "table-scroll composer-outcome-table");
        const table = element("table", "data-table");
        const head = element("thead");
        const headRow = element("tr");
        for (const label of ["#", "Client ID", "Status", "Detail"]) {
          headRow.append(element("th", undefined, label));
        }
        head.append(headRow);
        const body = element("tbody");
        for (const order of incomplete) {
          const row = element("tr");
          const identity = element("td", "mono-cell", shortId(order.client_order_id));
          identity.title = order.client_order_id;
          row.append(
            element("td", undefined, String(order.index + 1)),
            identity,
            element("td", undefined, order.status.replaceAll("_", " ")),
            element(
              "td",
              undefined,
              order.status === "failed"
                ? order.error ?? "Unknown creation failure"
                : "Not attempted after an earlier rung failed.",
            ),
          );
          body.append(row);
        }
        table.append(head, body);
        scroll.append(table);
        card.append(heading, scroll);
      }
    }
    return card;
  }

  #reviewActions(state: StrategyComposerState): HTMLElement {
    const wrapper = element("div", "composer-review-actions");
    const blockedReason = composerSubmissionBlockedReason(state);
    const isSubmitting = state.phase === "submitting";
    const outcome = state.outcome;
    const canSubmit =
      outcome === null || outcome.kind === "not_sent";

    if (canSubmit) {
      const button = element(
        "button",
        "button button-danger",
        isSubmitting
          ? "Submitting…"
          : outcome?.kind === "not_sent"
            ? "Retry exact request"
            : "Submit reviewed request",
      );
      button.type = "button";
      button.dataset.composerAction = "submit";
      button.disabled = isSubmitting || blockedReason !== null;
      wrapper.append(button);
    }
    if (outcome?.kind === "partial" && state.review?.mode === "span") {
      const resume = element(
        "button",
        "button button-warning",
        isSubmitting ? "Resuming…" : "Resume same span",
      );
      resume.type = "button";
      resume.dataset.composerAction = "resume";
      resume.disabled = isSubmitting || blockedReason !== null;
      wrapper.append(resume);
    }
    if (
      !isSubmitting &&
      outcome?.kind !== "succeeded" &&
      outcome?.kind !== "unknown"
    ) {
      const edit = element("button", "button button-secondary", "Edit request");
      edit.type = "button";
      edit.dataset.composerAction = "edit";
      wrapper.append(edit);
    }
    if (outcome?.kind === "succeeded") {
      const next = element("button", "button button-secondary", "Start new draft");
      next.type = "button";
      next.dataset.composerAction = "new";
      wrapper.append(next);
    }
    const gate = element("p", "composer-gate-copy");
    gate.textContent =
      blockedReason ??
      (state.review?.mode === "span"
        ? "Ready to submit the exact server-planned span."
        : "Ready to submit the exact reviewed single-order request.");
    wrapper.append(gate);
    return wrapper;
  }
}
