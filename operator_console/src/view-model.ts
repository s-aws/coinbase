import type {
  DashboardLogEntry,
  OperatorStealthOrder,
} from "./protocol/generated/operator-api";
import type {
  ConnectionPhase,
  ConsoleState,
  MarketObservation,
} from "./console-state";
import {
  classifyStrategyExposure,
  isActiveStrategyOrder,
  strategyDisplayStatus,
} from "./strategy-exposure";

export { isActiveStrategyOrder } from "./strategy-exposure";

export const MAX_NAVIGATION_ITEMS = 240;
export const MAX_EVIDENCE_ITEMS = 80;
export const MAX_RECENT_LOGS = 12;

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

export type AnchorActivityStatus =
  | "SCHEDULED"
  | "REARMING"
  | "BLOCKED"
  | "NOT SCHEDULED"
  | "DISABLED";

export interface AnchorActivityViewModel {
  readonly status: AnchorActivityStatus;
  readonly tone: EvidenceTone;
  readonly successfulReprices: number;
  readonly lastRepriceAt: string | null;
  readonly nextRepriceAt: string | null;
  readonly currentLogicalLimitPrice: number | null;
  readonly activeExchangePrice: number | null;
  readonly lastReferenceSource: string | null;
  readonly lastReferencePrice: number | null;
  readonly latestReason: string | null;
  readonly profitabilityBlockReason: string | null;
  readonly pendingRearmRequestedAt: string | null;
  readonly pendingRearmDesiredLimitPrice: number | null;
}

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
  readonly displayStatus: string;
  readonly conditionSummary: string;
  readonly sizingSummary: string;
  readonly anchorSummary: string;
  readonly anchorActivity: AnchorActivityViewModel;
  readonly exposureSummary: string;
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

export interface FeedHealthViewModel {
  readonly label: "Public" | "Private";
  readonly status: string;
  readonly detail: string;
  readonly tone: "positive" | "warning" | "critical" | "neutral";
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
  readonly activeLogicalOrderCount: number;
  readonly unresolvedExposureCount: number;
  readonly statusCounts: readonly StrategyStatusCount[];
  readonly repricing: RepricingOverviewViewModel;
  readonly feeRegime: FeeRegimeViewModel;
  readonly market: readonly MarketObservation[];
  readonly logs: readonly DashboardLogEntry[];
}

export interface StrategyStatusCount {
  readonly status: string;
  readonly count: number;
}

export interface RepricingOverviewViewModel {
  readonly activeCount: number;
  readonly totalExecuted: number;
  readonly lastTradeCount: number;
  readonly midpointCount: number;
  readonly topOfBookCount: number;
}

export interface FeeRegimeViewModel {
  readonly effectiveFeeRate: number | null;
  readonly takerFeeRate: number | null;
  readonly targetMovementFactor: number | null;
  readonly feeRegimeFactor: number | null;
  readonly volumeRatio: number | null;
  readonly overnightMarginActive: boolean | null;
  readonly marginWindowType: string | null;
}

export interface OperatorConsoleViewModel {
  readonly state: ConsoleState;
  readonly connection: ConnectionViewModel;
  readonly publicFeed: FeedHealthViewModel;
  readonly privateFeed: FeedHealthViewModel;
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

function orderTimestamp(order: OperatorStealthOrder): number {
  const value = order.updated_at ?? order.created_at;
  if (value == null) {
    return 0;
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : 0;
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
    status: strategyDisplayStatus(order),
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
  const anchor = anchorActivity(order);
  if (anchor.lastRepriceAt !== null) {
    evidence.push({
      key: `${order.client_order_id}:anchor-reprice-latest`,
      timestamp: anchor.lastRepriceAt,
      title: "Latest successful anchor reprice",
      detail: joinEvidenceFacts([
        anchor.successfulReprices === 0
          ? null
          : `${anchor.successfulReprices} successful reprice${anchor.successfulReprices === 1 ? "" : "s"} recorded`,
        `client ${order.client_order_id}`,
      ]),
      tone: "positive",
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

function summaryNumber(value: number | null): string {
  return value === null ? "unknown" : String(value);
}

function summaryDuration(value: number | null): string | null {
  return value === null ? null : `${value}s`;
}

function percentageOrAmount(
  value: number | null,
  distanceType: string | null,
): string | null {
  if (value === null) {
    return null;
  }
  return distanceType === "P" ? `${value * 100}%` : String(value);
}

export function conditionSummary(order: OperatorStealthOrder): string {
  if (!isRecord(order.reveal_condition_json)) {
    return order.reveal_condition_type ?? "No reveal condition available";
  }
  const condition = order.reveal_condition_json;
  const conditionType = (
    stringField(condition, "type") ??
    order.reveal_condition_type ??
    "unknown"
  ).toLowerCase();
  const holdDuration = summaryDuration(
    numberField(condition, "hold_duration_seconds"),
  );
  switch (conditionType) {
    case "price":
    case "price_threshold":
      return joinEvidenceFacts([
        `Price ${stringField(condition, "direction") ?? "threshold"}`,
        summaryNumber(numberField(condition, "price_threshold")),
        holdDuration === null ? null : `hold ${holdDuration}`,
      ]);
    case "time_delay": {
      const jitter = summaryDuration(numberField(condition, "jitter_seconds"));
      return joinEvidenceFacts([
        `Time delay ${summaryDuration(numberField(condition, "delay_seconds")) ?? "0s"}`,
        jitter === null ? null : `jitter ${jitter}`,
      ]);
    }
    case "spread":
      return joinEvidenceFacts([
        `Spread at most ${summaryNumber(numberField(condition, "max_spread"))}`,
        holdDuration === null ? null : `hold ${holdDuration}`,
      ]);
    case "cumulative_volume":
      return joinEvidenceFacts([
        "Historical cumulative volume",
        stringField(condition, "product_id"),
        `price ${summaryNumber(numberField(condition, "price_level"))}`,
        `volume ${summaryNumber(numberField(condition, "volume_threshold"))}`,
        summaryDuration(numberField(condition, "lookback_seconds")) === null
          ? null
          : `lookback ${summaryDuration(numberField(condition, "lookback_seconds"))}`,
      ]);
    case "product_ratio":
      return joinEvidenceFacts([
        "Historical product ratio",
        `${stringField(condition, "product_a") ?? "?"}/${stringField(condition, "product_b") ?? "?"}`,
        `${stringField(condition, "direction") ?? "threshold"} ${summaryNumber(numberField(condition, "ratio_threshold"))}`,
      ]);
    case "composite": {
      const conditions = condition.conditions;
      return joinEvidenceFacts([
        "Historical composite",
        stringField(condition, "operator"),
        Array.isArray(conditions)
          ? `${conditions.length} condition${conditions.length === 1 ? "" : "s"}`
          : null,
      ]);
    }
    default:
      return joinEvidenceFacts([
        order.reveal_condition_type ?? conditionType,
        formattedNumber(numberField(condition, "price_threshold"), "threshold"),
        holdDuration === null ? null : `hold ${holdDuration}`,
      ]);
  }
}

export function sizingSummary(order: OperatorStealthOrder): string {
  if (!isRecord(order.sizing_strategy_json)) {
    return "Fixed sizing (default)";
  }
  const sizing = order.sizing_strategy_json;
  const sizingType = (stringField(sizing, "type") ?? "fixed").toLowerCase();
  switch (sizingType) {
    case "adaptive": {
      const maximum = numberField(sizing, "max_reveal_percentage");
      const window = summaryDuration(numberField(sizing, "volume_window"));
      return joinEvidenceFacts([
        "Historical adaptive sizing",
        formattedNumber(numberField(sizing, "base_size"), "base"),
        formattedNumber(numberField(sizing, "reveal_multiplier"), "multiplier"),
        maximum === null ? null : `max ${maximum}%`,
        window === null ? null : `window ${window}`,
      ]);
    }
    case "tranche": {
      const rawTranches = sizing.tranches;
      const tranches = Array.isArray(rawTranches)
        ? rawTranches.filter(
            (value): value is number =>
              typeof value === "number" && Number.isFinite(value),
          )
        : [];
      return joinEvidenceFacts([
        "Tranche sizing",
        tranches.length === 0
          ? null
          : `${tranches.length} slice${tranches.length === 1 ? "" : "s"}`,
        tranches.length === 0 ? null : tranches.join(" / "),
        sizing.iceberg_mode === true ? "iceberg on" : "iceberg off",
      ]);
    }
    case "fixed":
      return "Fixed sizing";
    default:
      return `${sizingType} sizing`;
  }
}

export function anchorSummary(order: OperatorStealthOrder): string {
  if (
    !isRecord(order.anchor_repricing_policy_json) ||
    order.anchor_repricing_policy_json.enabled !== true
  ) {
    return "Anchor repricing disabled";
  }
  const policy = order.anchor_repricing_policy_json;
  const distanceType = stringField(policy, "distance_type");
  const updateMode = stringField(policy, "update_mode");
  const targetDistance = percentageOrAmount(
    numberField(policy, "target_distance"),
    distanceType,
  );
  const maximumDistance = percentageOrAmount(
    numberField(policy, "max_distance"),
    distanceType,
  );
  const interval = summaryDuration(
    numberField(policy, "fixed_interval_seconds"),
  );
  return joinEvidenceFacts([
    `Anchor ${stringField(policy, "reference_price_source") ?? "last_trade"}`,
    targetDistance === null ? null : `target ${targetDistance}`,
    maximumDistance === null ? null : `max ${maximumDistance}`,
    updateMode,
    updateMode === "fixed" && interval !== null
      ? `every ${interval}`
      : null,
  ]);
}

function anchorActivity(order: OperatorStealthOrder): AnchorActivityViewModel {
  const policy = isRecord(order.anchor_repricing_policy_json)
    ? order.anchor_repricing_policy_json
    : {};
  const state = isRecord(order.anchor_repricing_state_json)
    ? order.anchor_repricing_state_json
    : {};
  const history = Array.isArray(state.reprice_history)
    ? state.reprice_history.filter(
        (timestamp): timestamp is string =>
          typeof timestamp === "string" && timestamp !== "",
      )
    : [];
  const pendingRearm = isRecord(state.pending_rearm)
    ? state.pending_rearm
    : null;
  const repricingActive =
    order.status === "HIDDEN" ||
    order.status === "PENDING" ||
    order.status === "TRIGGERED" ||
    order.status === "REVEALED";
  const returnsToHidden =
    pendingRearm !== null && pendingRearm.return_to_hidden !== false;
  const nextRepriceAt = stringField(state, "next_reprice_at");
  const profitabilityBlockReason = stringField(
    state,
    "last_profitability_block_reason",
  );
  const latestReason = stringField(state, "reprice_reason");
  let status: AnchorActivityStatus;
  let tone: EvidenceTone;
  if (policy.enabled !== true) {
    status = "DISABLED";
    tone = "neutral";
  } else if (returnsToHidden) {
    status = "REARMING";
    tone = "warning";
  } else if (pendingRearm !== null || !repricingActive) {
    status = "NOT SCHEDULED";
    tone = "neutral";
  } else if (latestReason === "blocked_unprofitable") {
    status = "BLOCKED";
    tone = "warning";
  } else if (nextRepriceAt !== null) {
    status = "SCHEDULED";
    tone = "positive";
  } else {
    status = "NOT SCHEDULED";
    tone = "neutral";
  }
  return {
    status,
    tone,
    successfulReprices: history.length,
    lastRepriceAt: history.at(-1) ?? null,
    nextRepriceAt,
    currentLogicalLimitPrice: numberField(
      state,
      "current_logical_limit_price",
    ),
    activeExchangePrice: numberField(state, "active_exchange_price"),
    lastReferenceSource: stringField(state, "last_reference_source"),
    lastReferencePrice: numberField(state, "last_reference_price"),
    latestReason,
    profitabilityBlockReason,
    pendingRearmRequestedAt:
      pendingRearm === null ? null : stringField(pendingRearm, "requested_at"),
    pendingRearmDesiredLimitPrice:
      pendingRearm === null
        ? null
        : numberField(pendingRearm, "desired_limit_price"),
  };
}

export function exposureSummary(order: OperatorStealthOrder): string {
  const exposure = classifyStrategyExposure(order);
  if (exposure.provenClosedExternalCancellation) {
    return "Exchange exposure proven closed externally";
  }
  if (exposure.exchangeCancellationPending) {
    return "Cancellation pending · unresolved exchange exposure";
  }
  if (exposure.unresolvedExchangeExposure) {
    return "Unresolved exchange exposure";
  }
  if (exposure.activeAutomation) {
    return "Active automation · no projected exchange exposure";
  }
  return "No unresolved exchange exposure";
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
      displayStatus: strategyDisplayStatus(selected),
      conditionSummary: conditionSummary(selected),
      sizingSummary: sizingSummary(selected),
      anchorSummary: anchorSummary(selected),
      anchorActivity: anchorActivity(selected),
      exposureSummary: exposureSummary(selected),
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

function publicFeedViewModel(state: ConsoleState): FeedHealthViewModel {
  const health = state.dashboard?.engine_status.public_feed;
  if (health === undefined) {
    return {
      label: "Public",
      status: "Unknown",
      detail: "No public-feed health has been published",
      tone: "neutral",
    };
  }
  const connected = health.replica_health.connected_replicas;
  const configured = health.replica_health.configured_replicas;
  if (health.available) {
    return {
      label: "Public",
      status: "Live",
      detail: `${connected}/${configured} replicas connected; aggregate evidence is fresh`,
      tone: "positive",
    };
  }
  if (health.stopping) {
    return {
      label: "Public",
      status: "Offline",
      detail: "Public market-data workers are stopping",
      tone: "critical",
    };
  }
  if (!health.started || !health.continuity.armed) {
    return {
      label: "Public",
      status: "Waiting",
      detail: `${connected}/${configured} replicas connected; awaiting fresh public evidence`,
      tone: "warning",
    };
  }
  const age = health.continuity.last_evidence_age_seconds;
  return {
    label: "Public",
    status: "Blind",
    detail:
      age === null
        ? "Aggregate public market evidence is unavailable"
        : `No fresh public market evidence for ${age.toFixed(1)}s`,
    tone: "critical",
  };
}

function privateFeedViewModel(state: ConsoleState): FeedHealthViewModel {
  const health = state.dashboard?.engine_status.user_feed;
  if (health === undefined) {
    return {
      label: "Private",
      status: "Unknown",
      detail: "No private-feed health has been published",
      tone: "neutral",
    };
  }
  const execution =
    state.runtime?.execution_reconciliation ??
    state.dashboard?.engine_status.execution_reconciliation;
  if (execution !== undefined && execution.blocking_count > 0) {
    const quarantine = execution.quarantines[0];
    return {
      label: "Private",
      status: "Blocked",
      detail:
        quarantine === undefined
          ? `${execution.blocking_count} execution reconciliation quarantine(s) require operator review`
          : `${quarantine.client_order_id}: ${quarantine.quarantine_reason ?? quarantine.review_blocker ?? "execution reconciliation requires operator review"}`,
      tone: "critical",
    };
  }
  if (health.phase === "live") {
    return {
      label: "Private",
      status: "Live",
      detail: `Generation ${health.generation} is reconciled and live`,
      tone: "positive",
    };
  }
  if (health.phase === "desynchronized") {
    return {
      label: "Private",
      status: "Desynced",
      detail: `Generation ${health.generation} is reconnecting after ${health.desynchronization_count} desynchronization event(s)`,
      tone: "critical",
    };
  }
  return {
    label: "Private",
    status: "Syncing",
    detail:
      health.phase === "bootstrapping"
        ? `Reconciling generation ${health.generation} snapshot`
        : `Awaiting generation ${health.generation} snapshot`,
    tone: "warning",
  };
}

export function buildOperatorConsoleViewModel(
  state: ConsoleState,
): OperatorConsoleViewModel {
  const families = buildStrategyFamilies(state.stealth?.orders ?? {});
  const activeFamilies = families.filter((family) => family.active);
  const orders = Object.values(state.stealth?.orders ?? {});
  const statusCounts = new Map<string, number>();
  let activeLogicalOrderCount = 0;
  let unresolvedExposureCount = 0;
  for (const order of orders) {
    const exposure = classifyStrategyExposure(order);
    const status = strategyDisplayStatus(order);
    statusCounts.set(status, (statusCounts.get(status) ?? 0) + 1);
    if (exposure.activeForOperator) {
      activeLogicalOrderCount += 1;
    }
    if (exposure.unresolvedExchangeExposure) {
      unresolvedExposureCount += 1;
    }
  }
  const repricing = state.stealth?.repricing_stats;
  const engineStatus = state.dashboard?.engine_status;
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
    publicFeed: publicFeedViewModel(state),
    privateFeed: privateFeedViewModel(state),
    overview: {
      strategyCount: families.length,
      activeStrategyCount: activeFamilies.length,
      directOrderCount: Object.keys(state.dashboard?.orders ?? {}).length,
      positionCount: Object.keys(state.dashboard?.positions ?? {}).length,
      activeLogicalOrderCount,
      unresolvedExposureCount,
      statusCounts: [...statusCounts.entries()]
        .map(([status, count]) => ({ status, count }))
        .sort((left, right) =>
          left.status === right.status
            ? 0
            : left.status.localeCompare(right.status),
        ),
      repricing: {
        activeCount: repricing?.active_repricing_count ?? 0,
        totalExecuted: repricing?.total_reprices_executed ?? 0,
        lastTradeCount: repricing?.breakdown_by_source.last_trade ?? 0,
        midpointCount: repricing?.breakdown_by_source.midpoint ?? 0,
        topOfBookCount: repricing?.breakdown_by_source.top_of_book ?? 0,
      },
      feeRegime: {
        effectiveFeeRate: engineStatus?.effective_fee_rate ?? null,
        takerFeeRate: engineStatus?.taker_fee_rate ?? null,
        targetMovementFactor: engineStatus?.target_movement_factor ?? null,
        feeRegimeFactor: engineStatus?.fee_regime_factor ?? null,
        volumeRatio: engineStatus?.volume_ratio ?? null,
        overnightMarginActive: engineStatus?.overnight_margin_active ?? null,
        marginWindowType: engineStatus?.margin_window_type ?? null,
      },
      market,
      logs: (state.dashboard?.logs ?? []).slice(-MAX_RECENT_LOGS).reverse(),
    },
    strategies: buildNavigation(state, families),
    selectedStrategy: selectedStrategy(state, families),
  };
}
