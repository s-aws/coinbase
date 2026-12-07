import type {
  OperatorStealthOrder,
  StealthLifecycleDeliveryHealth,
} from "./protocol/generated/operator-api";
import type {
  ConsoleView as ConsoleViewId,
  StrategyScope,
} from "./console-state";
import type {
  AnchorActivityViewModel,
  EvidenceItem,
  OperatorConsoleViewModel,
  SelectedStrategyViewModel,
  StrategyNavigationItem,
} from "./view-model";
import { strategyDisplayStatus } from "./strategy-exposure";

export interface ConsoleViewCallbacks {
  readonly onSelectOrder: (clientOrderId: string) => void;
  readonly onViewChange: (view: ConsoleViewId) => void;
  readonly onStrategyScopeChange: (scope: StrategyScope) => void;
  readonly onStrategyQueryChange: (query: string) => void;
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

function requiredElement(
  root: ParentNode,
  selector: string,
): HTMLElement {
  const node = root.querySelector<HTMLElement>(selector);
  if (node === null) {
    throw new Error(`Operator console element is missing: ${selector}`);
  }
  return node;
}

function requiredInputElement(
  root: ParentNode,
  selector: string,
): HTMLInputElement {
  const node = requiredElement(root, selector);
  if (!(node instanceof HTMLInputElement)) {
    throw new Error(`Operator console input is invalid: ${selector}`);
  }
  return node;
}

function requiredProgressElement(
  root: ParentNode,
  selector: string,
): HTMLProgressElement {
  const node = requiredElement(root, selector);
  if (!(node instanceof HTMLProgressElement)) {
    throw new Error(`Operator console progress is invalid: ${selector}`);
  }
  return node;
}

function setText(root: ParentNode, selector: string, value: string): void {
  requiredElement(root, selector).textContent = value;
}

function formatTimestamp(value: string | number | null): string {
  if (value === null) {
    return "Not available";
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : new Intl.DateTimeFormat(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(date);
}

function formatNumber(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) {
    return "—";
  }
  return new Intl.NumberFormat(undefined, {
    maximumFractionDigits: Math.abs(value) < 0.01 ? 8 : 4,
  }).format(value);
}

function formatPrice(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) {
    return "—";
  }
  return new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 8,
  }).format(value);
}

function formatRate(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) {
    return "—";
  }
  return `${formatNumber(value * 100)}%`;
}

function shortId(value: string | null | undefined): string {
  if (value == null || value === "") {
    return "—";
  }
  return value.length > 18 ? `${value.slice(0, 8)}…${value.slice(-5)}` : value;
}

function statusTone(status: string): string {
  switch (status) {
    case "RUNNING":
    case "OPEN":
    case "EXECUTED":
    case "FILLED":
      return "positive";
    case "PAUSING":
    case "PAUSED":
    case "DRAINING":
    case "PENDING":
    case "TRIGGERED":
    case "REVEALED":
    case "CANCEL PENDING":
      return "warning";
    case "ERROR":
    case "FAILED":
    case "QUARANTINED":
      return "critical";
    default:
      return "neutral";
  }
}

function badge(label: string, tone = statusTone(label)): HTMLElement {
  return element("span", `badge badge-${tone}`, label);
}

function emptyState(title: string, detail: string): HTMLElement {
  const wrapper = element("div", "empty-state");
  wrapper.append(
    element("span", "empty-state-mark", "◇"),
    element("strong", undefined, title),
    element("p", undefined, detail),
  );
  return wrapper;
}

function factCard(label: string, value: string, detail?: string): HTMLElement {
  const card = element("div", "fact-card");
  card.append(
    element("span", "fact-label", label),
    element("strong", "fact-value", value),
  );
  if (detail !== undefined) {
    card.append(element("span", "fact-detail", detail));
  }
  return card;
}

function readableStateValue(value: string | null): string {
  return value === null ? "—" : value.replaceAll("_", " ");
}

function anchorFactCard(
  policySummary: string,
  activity: AnchorActivityViewModel,
): HTMLElement {
  const card = element("div", "fact-card");
  const heading = element("span", "anchor-fact-heading");
  heading.append(
    element("span", "fact-label", "Anchor"),
    badge(activity.status, activity.tone),
  );
  const activitySummary =
    activity.status === "DISABLED"
      ? "No repricing schedule"
      : [
          activity.lastRepriceAt === null
            ? "No recent successful reprice"
            : `Last ${formatTimestamp(activity.lastRepriceAt)}`,
          activity.nextRepriceAt === null
            ? "No next evaluation"
            : `Next ${formatTimestamp(activity.nextRepriceAt)}`,
          `${activity.successfulReprices} recent success${activity.successfulReprices === 1 ? "" : "es"}`,
        ].join(" · ");
  card.append(
    heading,
    element("strong", "fact-value", policySummary),
    element("span", "fact-detail", activitySummary),
  );
  return card;
}

function appendTableCell(row: HTMLTableRowElement, value: string): void {
  row.append(element("td", undefined, value));
}

function sameStrategyNavigation(
  left: readonly StrategyNavigationItem[],
  right: readonly StrategyNavigationItem[],
): boolean {
  return (
    left.length === right.length &&
    left.every((item, index) => {
      const other = right[index];
      if (other === undefined) {
        return false;
      }
      return (
        item.clientOrderId === other.clientOrderId &&
        item.depth === other.depth &&
        item.productId === other.productId &&
        item.side === other.side &&
        item.status === other.status &&
        item.active === other.active &&
        item.selected === other.selected &&
        item.childCount === other.childCount &&
        item.orphaned === other.orphaned
      );
    })
  );
}

export class OperatorConsoleView {
  readonly #root: HTMLElement;
  readonly #callbacks: ConsoleViewCallbacks;
  #pendingModel: OperatorConsoleViewModel | null = null;
  #animationFrame: number | null = null;
  #renderedStrategyItems: readonly StrategyNavigationItem[] | null = null;

  public constructor(root: HTMLElement, callbacks: ConsoleViewCallbacks) {
    this.#root = root;
    this.#callbacks = callbacks;
    this.#mount();
    this.#bindEvents();
  }

  public scheduleRender(model: OperatorConsoleViewModel): void {
    this.#pendingModel = model;
    if (this.#animationFrame !== null) {
      return;
    }
    this.#animationFrame = window.requestAnimationFrame(() => {
      this.#animationFrame = null;
      const pendingModel = this.#pendingModel;
      this.#pendingModel = null;
      if (pendingModel !== null) {
        this.#render(pendingModel);
      }
    });
  }

  public renderImmediately(model: OperatorConsoleViewModel): void {
    this.#pendingModel = null;
    if (this.#animationFrame !== null) {
      window.cancelAnimationFrame(this.#animationFrame);
      this.#animationFrame = null;
    }
    this.#render(model);
  }

  public destroy(): void {
    if (this.#animationFrame !== null) {
      window.cancelAnimationFrame(this.#animationFrame);
      this.#animationFrame = null;
    }
  }

  #mount(): void {
    this.#root.innerHTML = `
      <div class="console-frame">
        <header class="topbar">
          <div class="brand-lockup">
            <div class="brand-mark" aria-hidden="true"><span></span><span></span><span></span></div>
            <div>
              <p class="brand-kicker">Coinbase execution</p>
              <p class="brand-name">Operator Console</p>
            </div>
          </div>
          <nav class="top-navigation" aria-label="Console views">
            <button type="button" data-view="overview">Overview</button>
            <button type="button" data-view="strategies">Strategies</button>
            <button type="button" data-view="compose">Compose</button>
          </nav>
          <div class="session-cluster" aria-live="polite">
            <div class="connection-badges">
              <div class="connection-badge" id="connection-badge">
                <span class="connection-dot" aria-hidden="true"></span>
                <span>Browser · <span id="connection-label">Connecting</span></span>
              </div>
              <div class="connection-badge" id="public-feed-badge">
                <span class="connection-dot" aria-hidden="true"></span>
                <span>Public · <span id="public-feed-label">Unknown</span></span>
              </div>
              <div class="connection-badge" id="private-feed-badge">
                <span class="connection-dot" aria-hidden="true"></span>
                <span>Private · <span id="private-feed-label">Unknown</span></span>
              </div>
            </div>
            <div class="session-copy">
              <span id="connection-detail">Opening the operator session</span>
              <span id="last-sync">No server message yet</span>
            </div>
          </div>
        </header>

        <div class="protocol-alert" id="protocol-alert" role="alert" hidden>
          <span aria-hidden="true">!</span>
          <p id="protocol-alert-copy"></p>
        </div>

        <main class="main-content">
          <section class="view" id="overview-view" aria-labelledby="overview-title">
            <div class="page-heading">
              <div>
                <p class="eyebrow">Runtime monitor</p>
                <h1 id="overview-title">Execution at a glance</h1>
                <p>Authoritative runtime health with separately reviewed recovery controls.</p>
              </div>
              <span class="read-only-chip"><span aria-hidden="true">●</span> Reviewed recovery</span>
            </div>

            <section class="runtime-hero" aria-labelledby="runtime-heading">
              <div class="runtime-state-block">
                <p class="panel-kicker" id="runtime-heading">Engine state</p>
                <div class="runtime-state-line">
                  <span class="runtime-orbit" aria-hidden="true"><span></span></span>
                  <strong id="engine-state">Waiting</strong>
                </div>
                <p id="engine-caption">Waiting for the bootstrap projection.</p>
                <p class="timestamp-line">Projection <span id="runtime-timestamp">not available</span></p>
              </div>
              <div class="hero-facts">
                <div><span>Admission</span><strong id="admission-state">—</strong></div>
                <div><span>In flight</span><strong id="inflight-count">—</strong></div>
                <div><span>Active strategies</span><strong id="active-strategy-count">—</strong></div>
                <div><span>Positions</span><strong id="position-count">—</strong></div>
              </div>
            </section>

            <div id="runtime-recovery-root"></div>

            <div id="strategy-cleanup-root"></div>

            <div class="overview-grid">
              <section class="panel lifecycle-panel" aria-labelledby="lifecycle-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Delivery boundary</p>
                    <h2 id="lifecycle-heading">Lifecycle projection</h2>
                  </div>
                  <span id="lifecycle-health" class="badge badge-neutral">Waiting</span>
                </div>
                <div class="delivery-stat-grid" id="delivery-stats"></div>
                <div class="panel-note" id="delivery-note">No lifecycle evidence received yet.</div>
              </section>

              <section class="panel" aria-labelledby="strategy-health-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Logical and exchange boundary</p>
                    <h2 id="strategy-health-heading">Strategy activity</h2>
                  </div>
                  <span id="strategy-exposure-health" class="badge badge-neutral">Waiting</span>
                </div>
                <div class="delivery-stat-grid" id="strategy-health-stats"></div>
                <div class="status-count-list" id="strategy-status-counts" aria-label="Strategy status counts"></div>
                <div class="panel-note" id="strategy-repricing-note">No repricing evidence received yet.</div>
              </section>

              <section class="panel" aria-labelledby="fee-regime-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Execution economics</p>
                    <h2 id="fee-regime-heading">Fee regime</h2>
                  </div>
                  <span id="fee-regime-health" class="badge badge-neutral">Waiting</span>
                </div>
                <div class="delivery-stat-grid" id="fee-regime-stats"></div>
                <div class="panel-note" id="fee-regime-note">No fee-regime evidence received yet.</div>
              </section>

              <section class="panel" aria-labelledby="market-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Latest observations</p>
                    <h2 id="market-heading">Execution markets</h2>
                  </div>
                  <span class="subtle-count" id="market-count">0 products</span>
                </div>
                <div class="table-scroll">
                  <table class="data-table market-table">
                    <thead><tr><th>Product</th><th>Last</th><th>Bid</th><th>Ask</th><th>Source</th></tr></thead>
                    <tbody id="market-body"></tbody>
                  </table>
                </div>
                <div id="market-empty"></div>
              </section>

              <section class="panel" aria-labelledby="inflight-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Application boundary</p>
                    <h2 id="inflight-heading">In-flight work</h2>
                  </div>
                </div>
                <div class="compact-list" id="inflight-list"></div>
              </section>

              <section class="panel" aria-labelledby="logs-heading">
                <div class="panel-heading-row">
                  <div>
                    <p class="panel-kicker">Bounded runtime feed</p>
                    <h2 id="logs-heading">Recent operator log</h2>
                  </div>
                </div>
                <div class="log-list" id="log-list"></div>
              </section>
            </div>
          </section>

          <section class="view strategies-view" id="strategies-view" aria-labelledby="strategies-title" hidden>
            <div class="page-heading strategy-heading">
              <div>
                <p class="eyebrow">Strategy monitor</p>
                <h1 id="strategies-title">Active execution tree</h1>
                <p>Navigate logical orders, inspect exchange evidence, and review explicit per-order or root-owned changes.</p>
              </div>
              <div class="strategy-summary" aria-label="Strategy counts">
                <span><strong id="strategy-active-total">0</strong> active</span>
                <span><strong id="strategy-family-total">0</strong> total</span>
              </div>
            </div>

            <div class="strategy-workspace">
              <aside class="strategy-sidebar" aria-label="Strategy navigation">
                <div class="strategy-tools">
                  <label class="search-box">
                    <span class="visually-hidden">Search strategies</span>
                    <span aria-hidden="true">⌕</span>
                    <input id="strategy-search" type="search" placeholder="Product or client ID" autocomplete="off" />
                  </label>
                  <div class="segmented-control" aria-label="Strategy scope">
                    <button type="button" data-scope="active">Active</button>
                    <button type="button" data-scope="all">All</button>
                  </div>
                </div>
                <div class="strategy-list" id="strategy-list"></div>
                <p class="limit-note" id="strategy-limit-note" hidden></p>
              </aside>

              <section class="strategy-detail" aria-live="polite">
                <div id="strategy-detail-empty"></div>
                <div id="strategy-detail-content" hidden>
                  <div class="detail-heading">
                    <div>
                      <div class="detail-title-line">
                        <h2 id="selected-product">—</h2>
                        <span id="selected-status"></span>
                      </div>
                      <p id="selected-client-id">—</p>
                    </div>
                    <div class="selected-side" id="selected-side">—</div>
                  </div>

                  <div class="fact-grid" id="strategy-facts"></div>

                  <details class="anchor-activity" id="anchor-activity-details">
                    <summary>View anchor repricing details</summary>
                    <div class="anchor-activity-grid" id="anchor-activity-grid"></div>
                  </details>

                  <section class="detail-section" aria-labelledby="progress-heading">
                    <div class="section-heading-row">
                      <div>
                        <p class="panel-kicker">Authoritative quantities</p>
                        <h3 id="progress-heading">Execution progress</h3>
                      </div>
                      <strong id="progress-label">—</strong>
                    </div>
                    <progress id="strategy-progress" max="1" value="0">0%</progress>
                    <div class="progress-labels">
                      <span>Executed <strong id="executed-size">—</strong></span>
                      <span>Revealed <strong id="revealed-size">—</strong></span>
                      <span>Remaining <strong id="remaining-size">—</strong></span>
                    </div>
                  </section>

                  <section class="detail-section" aria-labelledby="identity-heading">
                    <div class="section-heading-row">
                      <div>
                        <p class="panel-kicker">Identity boundary</p>
                        <h3 id="identity-heading">Current placement evidence</h3>
                      </div>
                    </div>
                    <div class="identity-grid">
                      <div><span>Placement client order ID</span><code id="placement-client-id">—</code></div>
                      <div><span>Exchange order ID</span><code id="exchange-order-id">—</code></div>
                    </div>
                  </section>

                  <div id="strategy-interventions-root"></div>

                  <div id="strategy-maintenance-root"></div>

                  <section class="detail-section" aria-labelledby="family-heading">
                    <div class="section-heading-row">
                      <div>
                        <p class="panel-kicker">Flat lineage</p>
                        <h3 id="family-heading">Strategy family</h3>
                      </div>
                      <span class="subtle-count" id="family-count">0 orders</span>
                    </div>
                    <div class="table-scroll">
                      <table class="data-table family-table">
                        <thead><tr><th>Logical client ID</th><th>Status</th><th>Limit</th><th>Total</th><th>Executed</th></tr></thead>
                        <tbody id="family-body"></tbody>
                      </table>
                    </div>
                  </section>

                  <section class="detail-section" aria-labelledby="evidence-heading">
                    <div class="section-heading-row">
                      <div>
                        <p class="panel-kicker">Bounded evidence</p>
                        <h3 id="evidence-heading">Execution timeline</h3>
                      </div>
                      <span class="subtle-count" id="evidence-count">0 events</span>
                    </div>
                    <div class="evidence-list" id="evidence-list"></div>
                  </section>
                </div>
              </section>
            </div>

            <div id="strategy-backup-root"></div>
          </section>

          <section class="view compose-view" id="compose-view" aria-labelledby="compose-title" hidden>
            <div class="page-heading compose-heading">
              <div>
                <p class="eyebrow">Strategy composer</p>
                <h1 id="compose-title">Review before anything moves</h1>
                <p>Build one logical order or a server-planned span. Every submission is bound to an immutable reviewed request and explicit identity.</p>
              </div>
              <span class="admission-chip" id="compose-admission-chip">Admission required</span>
            </div>
            <div id="strategy-composer-root"></div>
          </section>
        </main>

        <footer class="console-footer">
          <span>Unified Operator Console</span>
          <span>Reviewed operations with conservative exchange-exposure monitoring · Sole supported browser operator client</span>
        </footer>
      </div>
    `;
  }

  #bindEvents(): void {
    this.#root.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) {
        return;
      }
      const viewButton = event.target.closest<HTMLButtonElement>("[data-view]");
      if (viewButton !== null) {
        const view = viewButton.dataset.view;
        if (view === "overview" || view === "strategies" || view === "compose") {
          this.#callbacks.onViewChange(view);
        }
        return;
      }
      const scopeButton = event.target.closest<HTMLButtonElement>("[data-scope]");
      if (scopeButton !== null) {
        const scope = scopeButton.dataset.scope;
        if (scope === "active" || scope === "all") {
          this.#callbacks.onStrategyScopeChange(scope);
        }
        return;
      }
      const strategyButton = event.target.closest<HTMLButtonElement>(
        "[data-client-order-id]",
      );
      const clientOrderId = strategyButton?.dataset.clientOrderId;
      if (clientOrderId !== undefined) {
        this.#callbacks.onSelectOrder(clientOrderId);
      }
    });

    requiredInputElement(this.#root, "#strategy-search").addEventListener(
      "input",
      (event) => {
        if (event.currentTarget instanceof HTMLInputElement) {
          this.#callbacks.onStrategyQueryChange(event.currentTarget.value);
        }
      },
    );
  }

  #render(model: OperatorConsoleViewModel): void {
    this.#renderConnection(model);
    this.#renderNavigation(model);
    this.#renderProtocolIssue(model);
    this.#renderOverview(model);
    this.#renderStrategies(model);
  }

  #renderConnection(model: OperatorConsoleViewModel): void {
    const badgeNode = requiredElement(this.#root, "#connection-badge");
    badgeNode.className = `connection-badge connection-${model.connection.tone}`;
    badgeNode.title = model.connection.detail;
    setText(this.#root, "#connection-label", model.connection.label);
    const publicBadge = requiredElement(this.#root, "#public-feed-badge");
    publicBadge.className = `connection-badge connection-${model.publicFeed.tone}`;
    publicBadge.title = model.publicFeed.detail;
    setText(this.#root, "#public-feed-label", model.publicFeed.status);
    const privateBadge = requiredElement(this.#root, "#private-feed-badge");
    privateBadge.className = `connection-badge connection-${model.privateFeed.tone}`;
    privateBadge.title = model.privateFeed.detail;
    setText(this.#root, "#private-feed-label", model.privateFeed.status);
    setText(this.#root, "#connection-detail", model.connection.detail);
    setText(
      this.#root,
      "#last-sync",
      model.connection.lastMessageAt === null
        ? "No server message yet"
        : `Last response ${formatTimestamp(model.connection.lastMessageAt)}`,
    );
  }

  #renderNavigation(model: OperatorConsoleViewModel): void {
    const overviewView = requiredElement(this.#root, "#overview-view");
    const strategiesView = requiredElement(this.#root, "#strategies-view");
    const composeView = requiredElement(this.#root, "#compose-view");
    overviewView.hidden = model.state.view !== "overview";
    strategiesView.hidden = model.state.view !== "strategies";
    composeView.hidden = model.state.view !== "compose";
    const admissionChip = requiredElement(this.#root, "#compose-admission-chip");
    const admissionOpen =
      model.state.connection.phase === "ready" &&
      model.state.runtime?.engine_state === "RUNNING" &&
      model.state.runtime.is_admitting;
    admissionChip.className = `admission-chip ${
      admissionOpen ? "admission-open" : "admission-closed"
    }`;
    admissionChip.textContent = admissionOpen
      ? "Admission open"
      : "Admission required";
    for (const button of this.#root.querySelectorAll<HTMLButtonElement>(
      "[data-view]",
    )) {
      const active = button.dataset.view === model.state.view;
      button.classList.toggle("active", active);
      if (active) {
        button.setAttribute("aria-current", "page");
      } else {
        button.removeAttribute("aria-current");
      }
    }
  }

  #renderProtocolIssue(model: OperatorConsoleViewModel): void {
    const alert = requiredElement(this.#root, "#protocol-alert");
    alert.hidden = model.state.protocolIssue === null;
    setText(
      this.#root,
      "#protocol-alert-copy",
      model.state.protocolIssue ?? "",
    );
  }

  #renderOverview(model: OperatorConsoleViewModel): void {
    const runtime = model.state.runtime;
    const engineState = runtime?.engine_state ?? "Waiting";
    setText(this.#root, "#engine-state", engineState);
    setText(
      this.#root,
      "#engine-caption",
      runtime === null
        ? "Waiting for the bootstrap projection."
        : runtime.is_stopping
          ? "Runtime wind-down is in progress."
          : runtime.is_admitting
            ? "Application admission is open."
            : "Application admission is closed.",
    );
    setText(
      this.#root,
      "#runtime-timestamp",
      formatTimestamp(runtime?.timestamp ?? null),
    );
    setText(
      this.#root,
      "#admission-state",
      runtime === null ? "—" : runtime.is_admitting ? "Open" : "Closed",
    );
    setText(
      this.#root,
      "#inflight-count",
      runtime === null ? "—" : String(runtime.total_inflight),
    );
    setText(
      this.#root,
      "#active-strategy-count",
      String(model.overview.activeStrategyCount),
    );
    setText(this.#root, "#position-count", String(model.overview.positionCount));
    requiredElement(this.#root, ".runtime-hero").setAttribute(
      "data-engine-tone",
      statusTone(engineState),
    );

    this.#renderLifecycle(runtime?.lifecycle_delivery ?? null);
    this.#renderStrategyHealth(model);
    this.#renderFeeRegime(model);
    this.#renderInflight(runtime?.inflight ?? {});
    this.#renderMarket(model);
    this.#renderLogs(model);
  }

  #renderLifecycle(delivery: StealthLifecycleDeliveryHealth | null): void {
    const health = requiredElement(this.#root, "#lifecycle-health");
    const stats = requiredElement(this.#root, "#delivery-stats");
    stats.replaceChildren();
    if (delivery === null) {
      health.className = "badge badge-neutral";
      health.textContent = "Waiting";
      setText(this.#root, "#delivery-note", "No lifecycle evidence received yet.");
      return;
    }
    const healthy =
      delivery.worker_running &&
      delivery.storage_available &&
      delivery.status_counts.QUARANTINED === 0;
    health.className = `badge badge-${healthy ? "positive" : "critical"}`;
    health.textContent = healthy ? "Healthy" : "Attention";
    for (const [label, value] of [
      ["Pending", delivery.status_counts.PENDING],
      ["Retry", delivery.status_counts.RETRY],
      ["Delivered", delivery.status_counts.DELIVERED],
      ["Quarantined", delivery.status_counts.QUARANTINED],
    ] as const) {
      stats.append(factCard(label, String(value)));
    }
    setText(
      this.#root,
      "#delivery-note",
      delivery.last_error !== null
        ? `Last error: ${delivery.last_error}`
        : delivery.total_undelivered > 0
          ? `${delivery.total_undelivered} lifecycle events remain undelivered.`
          : `Last delivery ${formatTimestamp(delivery.last_success_at)}`,
    );
  }

  #renderStrategyHealth(model: OperatorConsoleViewModel): void {
    const stats = requiredElement(this.#root, "#strategy-health-stats");
    stats.replaceChildren(
      factCard("Families", String(model.overview.strategyCount)),
      factCard("Active logical", String(model.overview.activeLogicalOrderCount)),
      factCard("Unresolved exposure", String(model.overview.unresolvedExposureCount)),
      factCard("Active repricing", String(model.overview.repricing.activeCount)),
    );

    const health = requiredElement(this.#root, "#strategy-exposure-health");
    const hasExposure = model.overview.unresolvedExposureCount > 0;
    health.className = `badge badge-${hasExposure ? "warning" : "positive"}`;
    health.textContent = hasExposure ? "Exposure review" : "No unresolved exposure";

    const statusCounts = requiredElement(this.#root, "#strategy-status-counts");
    statusCounts.replaceChildren();
    if (model.overview.statusCounts.length === 0) {
      statusCounts.append(element("span", "subtle-count", "No strategy rows"));
    } else {
      for (const item of model.overview.statusCounts) {
        statusCounts.append(
          badge(`${item.status} ${item.count}`, statusTone(item.status)),
        );
      }
    }

    const repricing = model.overview.repricing;
    setText(
      this.#root,
      "#strategy-repricing-note",
      `${repricing.totalExecuted} reprices executed · last trade ${repricing.lastTradeCount} · midpoint ${repricing.midpointCount} · top of book ${repricing.topOfBookCount}`,
    );
  }

  #renderFeeRegime(model: OperatorConsoleViewModel): void {
    const feeRegime = model.overview.feeRegime;
    const stats = requiredElement(this.#root, "#fee-regime-stats");
    stats.replaceChildren(
      factCard("Effective fee", formatRate(feeRegime.effectiveFeeRate)),
      factCard("Taker fee", formatRate(feeRegime.takerFeeRate)),
      factCard("Target factor", formatNumber(feeRegime.targetMovementFactor)),
      factCard("Regime factor", formatNumber(feeRegime.feeRegimeFactor)),
    );
    const hasFeeEvidence =
      feeRegime.effectiveFeeRate !== null || feeRegime.takerFeeRate !== null;
    const health = requiredElement(this.#root, "#fee-regime-health");
    health.className = `badge badge-${hasFeeEvidence ? "positive" : "neutral"}`;
    health.textContent = hasFeeEvidence ? "Projected" : "Unavailable";
    setText(
      this.#root,
      "#fee-regime-note",
      `Volume ratio ${formatNumber(feeRegime.volumeRatio)} · margin ${
        feeRegime.overnightMarginActive === null
          ? "unknown"
          : feeRegime.overnightMarginActive
            ? "overnight active"
            : "standard"
      } · window ${feeRegime.marginWindowType ?? "unavailable"}`,
    );
  }

  #renderInflight(inflight: Readonly<Record<string, number>>): void {
    const container = requiredElement(this.#root, "#inflight-list");
    container.replaceChildren();
    const entries = Object.entries(inflight).filter(([, count]) => count > 0);
    if (entries.length === 0) {
      container.append(
        emptyState(
          "No application work in flight",
          "The atomic admission boundary currently reports no registered work.",
        ),
      );
      return;
    }
    for (const [category, count] of entries) {
      const row = element("div", "compact-row");
      row.append(element("span", undefined, category), element("strong", undefined, String(count)));
      container.append(row);
    }
  }

  #renderMarket(model: OperatorConsoleViewModel): void {
    const body = requiredElement(this.#root, "#market-body");
    const empty = requiredElement(this.#root, "#market-empty");
    body.replaceChildren();
    empty.replaceChildren();
    setText(
      this.#root,
      "#market-count",
      `${model.overview.market.length} product${
        model.overview.market.length === 1 ? "" : "s"
      }`,
    );
    for (const observation of model.overview.market) {
      const row = element("tr");
      appendTableCell(row, observation.productId);
      appendTableCell(row, formatPrice(observation.price));
      appendTableCell(row, formatPrice(observation.bid));
      appendTableCell(row, formatPrice(observation.ask));
      appendTableCell(row, observation.sourceProductId);
      body.append(row);
    }
    if (model.overview.market.length === 0) {
      empty.append(
        emptyState(
          "Waiting for market observations",
          "Ticker and spread updates begin after bootstrap and are not replayed.",
        ),
      );
    }
  }

  #renderLogs(model: OperatorConsoleViewModel): void {
    const container = requiredElement(this.#root, "#log-list");
    container.replaceChildren();
    if (model.overview.logs.length === 0) {
      container.append(
        emptyState(
          "No recent operator logs",
          "The runtime projection carries a bounded log window.",
        ),
      );
      return;
    }
    for (const log of model.overview.logs) {
      const row = element("article", "log-row");
      row.append(
        badge(log.level, log.level === "ERROR" ? "critical" : "neutral"),
      );
      const copy = element("div");
      copy.append(
        element("p", undefined, log.message),
        element("time", undefined, formatTimestamp(log.timestamp)),
      );
      row.append(copy);
      container.append(row);
    }
  }

  #renderStrategies(model: OperatorConsoleViewModel): void {
    setText(
      this.#root,
      "#strategy-active-total",
      String(model.strategies.activeFamilies),
    );
    setText(
      this.#root,
      "#strategy-family-total",
      String(model.strategies.totalFamilies),
    );
    for (const button of this.#root.querySelectorAll<HTMLButtonElement>(
      "[data-scope]",
    )) {
      const active = button.dataset.scope === model.state.strategyScope;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    const search = requiredInputElement(
      this.#root,
      "#strategy-search",
    );
    if (document.activeElement !== search) {
      search.value = model.state.strategyQuery;
    }
    this.#renderStrategyList(model.strategies.items);
    const limitNote = requiredElement(this.#root, "#strategy-limit-note");
    limitNote.hidden = model.strategies.hiddenItems === 0;
    limitNote.textContent =
      model.strategies.hiddenItems === 0
        ? ""
        : `${model.strategies.hiddenItems} additional rows are hidden. Narrow the search to inspect them.`;
    this.#renderSelectedStrategy(model.selectedStrategy);
  }

  #renderStrategyList(items: readonly StrategyNavigationItem[]): void {
    if (
      this.#renderedStrategyItems !== null &&
      sameStrategyNavigation(items, this.#renderedStrategyItems)
    ) {
      return;
    }
    const container = requiredElement(this.#root, "#strategy-list");
    container.replaceChildren();
    if (items.length === 0) {
      container.append(
        emptyState(
          "No matching strategies",
          "Change the scope or search once the authoritative projection arrives.",
        ),
      );
      this.#renderedStrategyItems = items;
      return;
    }
    for (const item of items) {
      const button = element("button", "strategy-row");
      button.type = "button";
      button.dataset.clientOrderId = item.clientOrderId;
      button.dataset.depth = String(item.depth);
      button.classList.toggle("selected", item.selected);
      button.setAttribute("aria-pressed", String(item.selected));

      const icon = element(
        "span",
        `strategy-icon strategy-icon-${statusTone(item.status)}`,
        item.depth === 0 ? "◆" : "↳",
      );
      const copy = element("span", "strategy-row-copy");
      const title = element("span", "strategy-row-title");
      title.append(
        element("strong", undefined, item.productId),
        element("span", undefined, item.side),
      );
      const meta = element("span", "strategy-row-meta");
      meta.append(
        element("code", undefined, shortId(item.clientOrderId)),
        badge(item.status),
      );
      copy.append(title, meta);
      button.append(icon, copy);
      if (item.childCount > 0) {
        button.append(
          element("span", "child-count", String(item.childCount)),
        );
      }
      if (item.orphaned) {
        button.title = "Parent projection is unavailable";
      }
      container.append(button);
    }
    this.#renderedStrategyItems = items;
  }

  #renderSelectedStrategy(model: SelectedStrategyViewModel | null): void {
    const empty = requiredElement(this.#root, "#strategy-detail-empty");
    const content = requiredElement(this.#root, "#strategy-detail-content");
    if (model === null) {
      empty.replaceChildren(
        emptyState(
          "Select a logical order",
          "Choose a strategy to inspect its family and bounded execution evidence.",
        ),
      );
      empty.hidden = false;
      content.hidden = true;
      return;
    }
    empty.replaceChildren();
    empty.hidden = true;
    content.hidden = false;

    const order = model.selected;
    setText(this.#root, "#selected-product", order.product_id ?? "Unknown product");
    const selectedStatus = requiredElement(this.#root, "#selected-status");
    selectedStatus.replaceChildren(badge(model.displayStatus));
    setText(this.#root, "#selected-client-id", order.client_order_id);
    setText(this.#root, "#selected-side", order.side ?? "—");

    const facts = requiredElement(this.#root, "#strategy-facts");
    facts.replaceChildren(
      factCard("Limit price", formatPrice(order.limit_price)),
      factCard("Total size", formatNumber(order.total_size)),
      factCard("Visibility", formatNumber(order.visibility_score)),
      factCard("Reveal condition", model.conditionSummary),
      factCard("Sizing", model.sizingSummary),
      anchorFactCard(model.anchorSummary, model.anchorActivity),
      factCard("Exchange exposure", model.exposureSummary),
      factCard("Created", formatTimestamp(order.created_at ?? null)),
      factCard("Last placement", formatTimestamp(order.last_placement_at ?? null)),
    );
    this.#renderAnchorActivity(model.anchorActivity);

    const totalSize = order.total_size ?? 0;
    const executedSize = order.executed_size ?? 0;
    const progress = totalSize > 0 ? Math.min(1, Math.max(0, executedSize / totalSize)) : 0;
    const progressNode = requiredProgressElement(
      this.#root,
      "#strategy-progress",
    );
    progressNode.max = 1;
    progressNode.value = progress;
    setText(this.#root, "#progress-label", `${Math.round(progress * 100)}% executed`);
    setText(this.#root, "#executed-size", formatNumber(order.executed_size));
    setText(this.#root, "#revealed-size", formatNumber(order.revealed_size));
    setText(this.#root, "#remaining-size", formatNumber(order.remaining_size));

    const placementClientId = requiredElement(
      this.#root,
      "#placement-client-id",
    );
    placementClientId.textContent = model.activePlacementClientOrderId ?? "—";
    placementClientId.title = model.activePlacementClientOrderId ?? "";
    const exchangeOrderId = requiredElement(
      this.#root,
      "#exchange-order-id",
    );
    exchangeOrderId.textContent = model.activeExchangeOrderId ?? "—";
    exchangeOrderId.title = model.activeExchangeOrderId ?? "";

    this.#renderFamily(model.familyOrders, order.client_order_id);
    this.#renderEvidence(model.evidence);
  }

  #renderAnchorActivity(activity: AnchorActivityViewModel): void {
    const details = requiredElement(this.#root, "#anchor-activity-details");
    details.hidden = activity.status === "DISABLED";
    const grid = requiredElement(this.#root, "#anchor-activity-grid");
    const reference = [
      activity.lastReferenceSource?.replaceAll("_", " ") ?? null,
      activity.lastReferencePrice === null
        ? null
        : formatPrice(activity.lastReferencePrice),
    ]
      .filter((value): value is string => value !== null)
      .join(" · ");
    const cards = [
      factCard(
        "Current logical limit",
        formatPrice(activity.currentLogicalLimitPrice),
      ),
      factCard("Active venue limit", formatPrice(activity.activeExchangePrice)),
      factCard("Latest reference", reference === "" ? "—" : reference),
      factCard("Latest decision", readableStateValue(activity.latestReason)),
      factCard(
        "Last successful reprice",
        formatTimestamp(activity.lastRepriceAt),
      ),
      factCard("Next evaluation", formatTimestamp(activity.nextRepriceAt)),
    ];
    if (
      activity.status === "BLOCKED" &&
      activity.profitabilityBlockReason !== null
    ) {
      cards.push(
        factCard(
          "Profitability block",
          readableStateValue(activity.profitabilityBlockReason),
        ),
      );
    }
    if (activity.status === "REARMING") {
      cards.push(
        factCard(
          "Pending rearm",
          `Desired ${formatPrice(activity.pendingRearmDesiredLimitPrice)}`,
          `Requested ${formatTimestamp(activity.pendingRearmRequestedAt)}`,
        ),
      );
    }
    grid.replaceChildren(...cards);
  }

  #renderFamily(
    orders: readonly OperatorStealthOrder[],
    selectedClientOrderId: string,
  ): void {
    setText(
      this.#root,
      "#family-count",
      `${orders.length} order${orders.length === 1 ? "" : "s"}`,
    );
    const body = requiredElement(this.#root, "#family-body");
    body.replaceChildren();
    for (const order of orders) {
      const row = element("tr");
      row.classList.toggle(
        "selected-family-row",
        order.client_order_id === selectedClientOrderId,
      );
      const idCell = element("td");
      const idCode = element("code", undefined, shortId(order.client_order_id));
      idCode.title = order.client_order_id;
      idCell.append(idCode);
      row.append(idCell);
      const statusCell = element("td");
      const displayStatus = strategyDisplayStatus(order);
      statusCell.append(badge(displayStatus, statusTone(displayStatus)));
      row.append(statusCell);
      appendTableCell(row, formatPrice(order.limit_price));
      appendTableCell(row, formatNumber(order.total_size));
      appendTableCell(row, formatNumber(order.executed_size));
      body.append(row);
    }
  }

  #renderEvidence(items: readonly EvidenceItem[]): void {
    setText(
      this.#root,
      "#evidence-count",
      `${items.length} event${items.length === 1 ? "" : "s"}`,
    );
    const container = requiredElement(this.#root, "#evidence-list");
    container.replaceChildren();
    if (items.length === 0) {
      container.append(
        emptyState(
          "No execution evidence yet",
          "The selected logical order has no projected placement or execution events.",
        ),
      );
      return;
    }
    for (const item of items) {
      const row = element("article", `evidence-row evidence-${item.tone}`);
      row.append(element("span", "evidence-marker"));
      const copy = element("div", "evidence-copy");
      copy.append(
        element("strong", undefined, item.title),
        element("p", undefined, item.detail),
        element("time", undefined, formatTimestamp(item.timestamp)),
      );
      row.append(copy);
      container.append(row);
    }
  }
}
