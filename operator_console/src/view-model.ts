import type {
  DashboardLogEntry,
  OperatorStealthOrder,
} from "./protocol/generated/operator-api";
import type {
  ConnectionPhase,
  ConsoleState,
  MarketObservation,
} from "./console-state";

export const MAX_NAVIGATION_ITEMS = 240;
export const MAX_EVIDENCE_ITEMS = 80;
export const MAX_RECENT_LOGS = 12;

const ACTIVE_STATUSES = new Set([
  "HIDDEN",
  "PENDING",
  "TRIGGERED",
  "REVEALED",
]);

type UnknownRecord = Readonly<Record<string, unknown>>;

export interface StrategyFamily {
  readonly familyId: string;
  readonly root: OperatorStealthOrder | null;
  readonly children: readonly OperatorStealthOrder[];
  readonly active: boolean;
  readonly orphaned: boolean;
}

export interface StrategyNavigationItem {
  readonly clientOrderId: string;
  readonly depth: 0 | 1;
  readonly productId: string;
  readonly side: string;
  readonly status: string;
  readonly active: boolean;
  readonly selected: boolean;
  readonly childCount: number;
  readonly orphaned: boolean;
}

export type EvidenceTone = "neutral" | "positive" | "warning" | "critical";

export interface EvidenceItem {
  readonly key: string;
  readonly timestamp: string | null;
  readonly title: string;
  readonly detail: string;
  readonly tone: EvidenceTone;
}

export interface SelectedStrategyViewModel {
  readonly family: StrategyFamily;
  readonly selected: OperatorStealthOrder;
  readonly familyOrders: readonly OperatorStealthOrder[];
  readonly evidence: readonly EvidenceItem[];
  readonly conditionSummary: string;
  readonly activePlacementClientOrderId: string | null;
  readonly activeExchangeOrderId: string | null;
}

export interface ConnectionViewModel {
  readonly phase: ConnectionPhase;
  readonly label: string;
  readonly detail: string;
  readonly tone: "positive" | "warning" | "critical" | "neutral";
  readonly lastMessageAt: number | null;
  readonly retryAt: number | null;
}

export interface StrategyNavigationViewModel {
  readonly items: readonly StrategyNavigationItem[];
  readonly totalFamilies: number;
  readonly activeFamilies: number;
  readonly matchedFamilies: number;
  readonly hiddenItems: number;
}

export interface OverviewViewModel {
  readonly strategyCount: number;
  readonly activeStrategyCount: number;
  readonly directOrderCount: number;
  readonly positionCount: number;
  readonly market: readonly MarketObservation[];
  readonly logs: readonly DashboardLogEntry[];
}

export interface OperatorConsoleViewModel {
  readonly state: ConsoleState;
  readonly connection: ConnectionViewModel;
  readonly overview: OverviewViewModel;
  readonly strategies: StrategyNavigationViewModel;
  readonly selectedStrategy: SelectedStrategyViewModel | null;
}

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringField(record: UnknownRecord, field: string): string | null {
  const value = record[field];
  return typeof value === "string" && value !== "" ? value : null;
}

function numberField(record: UnknownRecord, field: string): number | null {
  const value = record[field];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function recordField(record: UnknownRecord, field: string): UnknownRecord | null {
  const value = record[field];
  return isRecord(value) ? value : null;
}

function orderTimestamp(order: OperatorStealthOrder): number {
  const value = order.updated_at ?? order.created_at;
  if (value == null) {
    return 0;
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function cancellationIsPending(order: OperatorStealthOrder): boolean {
  if (!isRecord(order.anchor_repricing_state_json)) {
    return false;
  }
  const state = order.anchor_repricing_state_json;
  const pendingRearm = recordField(state, "pending_rearm");
  return (
    stringField(state, "operator_cancel_requested_at") !== null ||
    stringField(state, "active_placement_client_order_id") !== null ||
    stringField(state, "active_exchange_order_id") !== null ||
    (pendingRearm !== null && pendingRearm.return_to_hidden === false)
  );
}

export function isActiveStrategyOrder(order: OperatorStealthOrder): boolean {
  return (
    (order.status !== undefined && ACTIVE_STATUSES.has(order.status)) ||
    cancellationIsPending(order)
  );
}

function compareOrders(
  left: OperatorStealthOrder,
  right: OperatorStealthOrder,
): number {
  const byTime = orderTimestamp(right) - orderTimestamp(left);
  if (byTime !== 0) {
    return byTime;
  }
  return left.client_order_id.localeCompare(right.client_order_id);
}

function familyProduct(family: StrategyFamily): string {
  return family.root?.product_id ?? family.children[0]?.product_id ?? "";
}

function familyTimestamp(family: StrategyFamily): number {
  const order = family.root ?? family.children[0];
  return order === undefined ? 0 : orderTimestamp(order);
}

export function buildStrategyFamilies(
  orders: Readonly<Record<string, OperatorStealthOrder>>,
): readonly StrategyFamily[] {
  const roots = new Map<string, OperatorStealthOrder>();
  const childrenByParent = new Map<string, OperatorStealthOrder[]>();

  for (const order of Object.values(orders)) {
    const parentClientOrderId = order.parent_client_order_id;
    if (parentClientOrderId == null) {
      roots.set(order.client_order_id, order);
      continue;
    }
    const siblings = childrenByParent.get(parentClientOrderId) ?? [];
    siblings.push(order);
    childrenByParent.set(parentClientOrderId, siblings);
  }

  const families: StrategyFamily[] = [];
  for (const root of roots.values()) {
    const children = [...(childrenByParent.get(root.client_order_id) ?? [])].sort(
      compareOrders,
    );
    families.push({
      familyId: root.client_order_id,
      root,
      children,
      active: [root, ...children].some(isActiveStrategyOrder),
      orphaned: false,
    });
    childrenByParent.delete(root.client_order_id);
  }
  for (const [parentClientOrderId, children] of childrenByParent) {
    const sortedChildren = [...children].sort(compareOrders);
    families.push({
      familyId: parentClientOrderId,
      root: null,
      children: sortedChildren,
      active: sortedChildren.some(isActiveStrategyOrder),
      orphaned: true,
    });
  }

  return families.sort((left, right) => {
    if (left.active !== right.active) {
      return left.active ? -1 : 1;
    }
    const leftTime = familyTimestamp(left);
    const rightTime = familyTimestamp(right);
    const byTime = rightTime - leftTime;
    if (byTime !== 0) {
      return byTime;
    }
    return familyProduct(left).localeCompare(familyProduct(right));
  });
}

function familyMatches(family: StrategyFamily, query: string): boolean {
  if (query === "") {
    return true;
  }
  return [family.root, ...family.children]
    .filter((order): order is OperatorStealthOrder => order !== null)
    .some((order) =>
      [
        order.client_order_id,
        order.parent_client_order_id,
        order.product_id,
        order.side,
        order.status,
      ]
        .filter((value): value is string => typeof value === "string")
        .some((value) => value.toLowerCase().includes(query)),
    );
}

function navigationItem(
  order: OperatorStealthOrder,
  depth: 0 | 1,
  selectedOrderId: string | null,
  childCount: number,
  orphaned: boolean,
): StrategyNavigationItem {
  return {
    clientOrderId: order.client_order_id,
    depth,
    productId: order.product_id ?? "Unknown product",
    side: order.side ?? "—",
    status: cancellationIsPending(order)
      ? "CANCEL PENDING"
      : (order.status ?? "UNKNOWN"),
    active: isActiveStrategyOrder(order),
    selected: selectedOrderId === order.client_order_id,
    childCount,
    orphaned,
  };
}

function buildNavigation(
  state: ConsoleState,
  families: readonly StrategyFamily[],
): StrategyNavigationViewModel {
  const query = state.strategyQuery.trim().toLowerCase();
  const scoped = families.filter(
    (family) =>
      (state.strategyScope === "all" || family.active) &&
      familyMatches(family, query),
  );
  const allItems: StrategyNavigationItem[] = [];
  for (const family of scoped) {
    if (family.root !== null) {
      allItems.push(
        navigationItem(
          family.root,
          0,
          state.selectedOrderId,
          family.children.length,
          false,
        ),
      );
      for (const child of family.children) {
        allItems.push(
          navigationItem(child, 1, state.selectedOrderId, 0, false),
        );
      }
      continue;
    }
    for (const child of family.children) {
      allItems.push(
        navigationItem(child, 0, state.selectedOrderId, 0, true),
      );
    }
  }
  return {
    items: allItems.slice(0, MAX_NAVIGATION_ITEMS),
    totalFamilies: families.length,
    activeFamilies: families.filter((family) => family.active).length,
    matchedFamilies: scoped.length,
    hiddenItems: Math.max(0, allItems.length - MAX_NAVIGATION_ITEMS),
  };
}

function evidenceTone(status: string | null): EvidenceTone {
  switch (status) {
    case "FILLED":
    case "EXECUTED":
    case "OPEN":
      return "positive";
    case "FAILED":
    case "ERROR":
    case "QUARANTINED":
      return "critical";
    case "CANCELLED":
    case "EXPIRED":
    case "RETRY":
      return "warning";
    default:
      return "neutral";
  }
}

function joinEvidenceFacts(facts: readonly (string | null)[]): string {
  const present = facts.filter((fact): fact is string => fact !== null);
  return present.length === 0 ? "No additional wire evidence" : present.join(" · ");
}

function formattedNumber(value: number | null, label: string): string | null {
  return value === null ? null : `${label} ${value}`;
}

function revealedOrderEvidence(
  order: OperatorStealthOrder,
  evidence: EvidenceItem[],
  placementClientOrderIds: Set<string>,
): void {
  for (const [index, rawEvent] of (order.revealed_orders ?? []).entries()) {
    if (!isRecord(rawEvent)) {
      continue;
    }
    const placementClientOrderId = stringField(
      rawEvent,
      "placement_client_order_id",
    );
    if (placementClientOrderId !== null) {
      placementClientOrderIds.add(placementClientOrderId);
    }
    const exchangeOrderId =
      stringField(rawEvent, "exchange_order_id") ??
      stringField(rawEvent, "order_id");
    const status = stringField(rawEvent, "status");
    const placementSucceeded = rawEvent.placement_success;
    const timestamp =
      stringField(rawEvent, "timestamp") ??
      stringField(rawEvent, "created_at") ??
      stringField(rawEvent, "placed_at") ??
      order.last_placement_at ??
      order.updated_at ??
      null;
    evidence.push({
      key: `${order.client_order_id}:reveal:${index}`,
      timestamp,
      title:
        placementSucceeded === true
          ? "Placement accepted"
          : placementSucceeded === false
            ? "Placement failed"
            : "Placement evidence",
      detail: joinEvidenceFacts([
        placementClientOrderId === null
          ? null
          : `client ${placementClientOrderId}`,
        exchangeOrderId === null ? null : `exchange ${exchangeOrderId}`,
        status,
        stringField(rawEvent, "error"),
      ]),
      tone:
        placementSucceeded === false ? "critical" : evidenceTone(status),
    });
  }
}

function strategyLifecycleEvidence(
  order: OperatorStealthOrder,
  evidence: EvidenceItem[],
): void {
  if (order.created_at != null) {
    evidence.push({
      key: `${order.client_order_id}:created`,
      timestamp: order.created_at,
      title: "Strategy created",
      detail: `client ${order.client_order_id}`,
      tone: "neutral",
    });
  }
  if (order.condition_first_met_at != null) {
    evidence.push({
      key: `${order.client_order_id}:condition-met`,
      timestamp: order.condition_first_met_at,
      title: "Reveal condition first met",
      detail: `client ${order.client_order_id}`,
      tone: "neutral",
    });
  }
  if (order.condition_confirmed_at != null) {
    evidence.push({
      key: `${order.client_order_id}:condition-confirmed`,
      timestamp: order.condition_confirmed_at,
      title: "Reveal condition confirmed",
      detail: `client ${order.client_order_id}`,
      tone: "positive",
    });
  }
  if (order.failure_reason != null && order.failure_reason !== "") {
    evidence.push({
      key: `${order.client_order_id}:failure`,
      timestamp: order.updated_at ?? null,
      title: "Strategy failure",
      detail: order.failure_reason,
      tone: "critical",
    });
  }
}

function directOrderEvidence(
  state: ConsoleState,
  logicalClientOrderIds: ReadonlySet<string>,
  placementClientOrderIds: ReadonlySet<string>,
  evidence: EvidenceItem[],
): void {
  for (const [projectionKey, rawOrder] of Object.entries(
    state.dashboard?.orders ?? {},
  )) {
    if (!isRecord(rawOrder)) {
      continue;
    }
    const clientOrderId = stringField(rawOrder, "client_order_id");
    if (
      !logicalClientOrderIds.has(projectionKey) &&
      !placementClientOrderIds.has(projectionKey) &&
      (clientOrderId === null ||
        (!logicalClientOrderIds.has(clientOrderId) &&
          !placementClientOrderIds.has(clientOrderId)))
    ) {
      continue;
    }
    const status = stringField(rawOrder, "status");
    const exchangeOrderId = stringField(rawOrder, "order_id");
    evidence.push({
      key: `direct:${projectionKey}`,
      timestamp: stringField(rawOrder, "updated_at"),
      title: status === null ? "Execution update" : `Execution ${status}`,
      detail: joinEvidenceFacts([
        clientOrderId === null ? null : `client ${clientOrderId}`,
        exchangeOrderId === null ? null : `exchange ${exchangeOrderId}`,
        formattedNumber(numberField(rawOrder, "price"), "price"),
        formattedNumber(numberField(rawOrder, "filled_size"), "filled"),
        formattedNumber(numberField(rawOrder, "size"), "size"),
      ]),
      tone: evidenceTone(status),
    });
  }
}

function lifecycleDeliveryEvidence(
  state: ConsoleState,
  logicalClientOrderIds: ReadonlySet<string>,
  evidence: EvidenceItem[],
): void {
  for (const quarantine of state.runtime?.lifecycle_delivery.quarantines ?? []) {
    if (!logicalClientOrderIds.has(quarantine.client_order_id)) {
      continue;
    }
    evidence.push({
      key: `quarantine:${quarantine.event_id}`,
      timestamp: quarantine.quarantined_at,
      title: "Lifecycle delivery quarantined",
      detail: joinEvidenceFacts([
        `event ${quarantine.event_id}`,
        `attempts ${quarantine.attempt_count}`,
        quarantine.last_error,
      ]),
      tone: "critical",
    });
  }
}

function matchingLogEvidence(
  state: ConsoleState,
  logicalClientOrderIds: ReadonlySet<string>,
  evidence: EvidenceItem[],
): void {
  for (const [index, log] of (state.dashboard?.logs ?? []).entries()) {
    const contextText = JSON.stringify(log.context);
    if (
      ![...logicalClientOrderIds].some(
        (clientOrderId) =>
          log.message.includes(clientOrderId) ||
          contextText.includes(clientOrderId),
      )
    ) {
      continue;
    }
    evidence.push({
      key: `log:${index}:${log.timestamp}`,
      timestamp: log.timestamp,
      title: `${log.level} operator log`,
      detail: log.message,
      tone:
        log.level === "ERROR"
          ? "critical"
          : log.level === "WARNING"
            ? "warning"
            : "neutral",
    });
  }
}

function evidenceTimestamp(item: EvidenceItem): number {
  if (item.timestamp === null) {
    return 0;
  }
  const parsed = Date.parse(item.timestamp);
  return Number.isFinite(parsed) ? parsed : 0;
}

function buildEvidence(
  state: ConsoleState,
  orders: readonly OperatorStealthOrder[],
): readonly EvidenceItem[] {
  const evidence: EvidenceItem[] = [];
  const logicalClientOrderIds = new Set(
    orders.map((order) => order.client_order_id),
  );
  const placementClientOrderIds = new Set<string>();

  for (const order of orders) {
    strategyLifecycleEvidence(order, evidence);
    revealedOrderEvidence(order, evidence, placementClientOrderIds);
    if (isRecord(order.anchor_repricing_state_json)) {
      const activePlacementClientOrderId = stringField(
        order.anchor_repricing_state_json,
        "active_placement_client_order_id",
      );
      if (activePlacementClientOrderId !== null) {
        placementClientOrderIds.add(activePlacementClientOrderId);
      }
    }
  }
  directOrderEvidence(
    state,
    logicalClientOrderIds,
    placementClientOrderIds,
    evidence,
  );
  lifecycleDeliveryEvidence(state, logicalClientOrderIds, evidence);
  matchingLogEvidence(state, logicalClientOrderIds, evidence);

  return evidence
    .sort((left, right) => evidenceTimestamp(right) - evidenceTimestamp(left))
    .slice(0, MAX_EVIDENCE_ITEMS);
}

function conditionSummary(order: OperatorStealthOrder): string {
  if (!isRecord(order.reveal_condition_json)) {
    return order.reveal_condition_type ?? "No reveal condition available";
  }
  const condition = order.reveal_condition_json;
  return joinEvidenceFacts([
    order.reveal_condition_type ?? null,
    formattedNumber(numberField(condition, "price_threshold"), "threshold"),
    formattedNumber(
      numberField(condition, "hold_duration_seconds"),
      "hold seconds",
    ),
  ]);
}

function selectedStrategy(
  state: ConsoleState,
  families: readonly StrategyFamily[],
): SelectedStrategyViewModel | null {
  if (state.selectedOrderId === null) {
    return null;
  }
  for (const family of families) {
    const familyOrders = [family.root, ...family.children].filter(
      (order): order is OperatorStealthOrder => order !== null,
    );
    const selected = familyOrders.find(
      (order) => order.client_order_id === state.selectedOrderId,
    );
    if (selected === undefined) {
      continue;
    }
    const anchorState = isRecord(selected.anchor_repricing_state_json)
      ? selected.anchor_repricing_state_json
      : {};
    return {
      family,
      selected,
      familyOrders,
      evidence: buildEvidence(state, familyOrders),
      conditionSummary: conditionSummary(selected),
      activePlacementClientOrderId: stringField(
        anchorState,
        "active_placement_client_order_id",
      ),
      activeExchangeOrderId: stringField(
        anchorState,
        "active_exchange_order_id",
      ),
    };
  }
  return null;
}

function connectionViewModel(state: ConsoleState): ConnectionViewModel {
  const phase = state.connection.phase;
  const labels: Readonly<Record<ConnectionPhase, string>> = {
    connecting: "Connecting",
    bootstrapping: "Bootstrapping",
    ready: "Live",
    stale: "Stale",
    reconnecting: "Reconnecting",
    error: "Error",
    disconnected: "Offline",
  };
  const tone: ConnectionViewModel["tone"] =
    phase === "ready"
      ? "positive"
      : phase === "stale" || phase === "reconnecting"
        ? "warning"
        : phase === "error" || phase === "disconnected"
          ? "critical"
          : "neutral";
  return {
    phase,
    label: labels[phase],
    detail: state.connection.detail,
    tone,
    lastMessageAt: state.connection.lastMessageAt,
    retryAt: state.connection.retryAt,
  };
}

export function buildOperatorConsoleViewModel(
  state: ConsoleState,
): OperatorConsoleViewModel {
  const families = buildStrategyFamilies(state.stealth?.orders ?? {});
  const activeFamilies = families.filter((family) => family.active);
  const market = state.marketOrder
    .map((productId) => state.market[productId])
    .filter(
      (observation): observation is MarketObservation =>
        observation !== undefined,
    )
    .sort((left, right) => left.productId.localeCompare(right.productId));
  return {
    state,
    connection: connectionViewModel(state),
    overview: {
      strategyCount: families.length,
      activeStrategyCount: activeFamilies.length,
      directOrderCount: Object.keys(state.dashboard?.orders ?? {}).length,
      positionCount: Object.keys(state.dashboard?.positions ?? {}).length,
      market,
      logs: (state.dashboard?.logs ?? []).slice(-MAX_RECENT_LOGS).reverse(),
    },
    strategies: buildNavigation(state, families),
    selectedStrategy: selectedStrategy(state, families),
  };
}
