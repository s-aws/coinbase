import type {
  DashboardState,
  OperatorCapabilities,
  OperatorStealthOrder,
  ProductCatalog,
  RuntimeStatus,
  RuntimeStatusResult,
  SessionBootstrapResult,
  SpreadNotificationParams,
  StealthOrdersProjection,
  TickerNotificationParams,
} from "./protocol/generated/operator-api";

export const MAX_CLIENT_LOGS = 100;
export const MAX_MARKET_PRODUCTS = 128;

export type ConsoleView = "overview" | "strategies" | "compose";
export type StrategyScope = "active" | "all";
export type ConnectionPhase =
  | "connecting"
  | "bootstrapping"
  | "ready"
  | "stale"
  | "reconnecting"
  | "error"
  | "disconnected";

export interface ConnectionState {
  readonly phase: ConnectionPhase;
  readonly detail: string;
  readonly attempt: number;
  readonly lastMessageAt: number | null;
  readonly retryAt: number | null;
}

export interface MarketObservation {
  readonly productId: string;
  readonly sourceProductId: string;
  readonly price: number | null;
  readonly price24h: number | null;
  readonly bid: number | null;
  readonly ask: number | null;
  readonly mid: number | null;
  readonly observedAt: number;
}

export interface ConsoleState {
  readonly connection: ConnectionState;
  readonly capabilities: OperatorCapabilities | null;
  readonly products: ProductCatalog | null;
  readonly runtime: RuntimeStatus | null;
  readonly dashboard: DashboardState | null;
  readonly stealth: StealthOrdersProjection | null;
  readonly market: Readonly<Record<string, MarketObservation>>;
  readonly marketOrder: readonly string[];
  readonly serverTime: string | null;
  readonly selectedOrderId: string | null;
  readonly view: ConsoleView;
  readonly strategyScope: StrategyScope;
  readonly strategyQuery: string;
  readonly protocolIssue: string | null;
}

export type ConsoleAction =
  | { readonly type: "connection"; readonly connection: ConnectionState }
  | { readonly type: "message-observed"; readonly observedAt: number }
  | { readonly type: "bootstrap"; readonly result: SessionBootstrapResult }
  | { readonly type: "runtime-status"; readonly result: RuntimeStatusResult }
  | {
      readonly type: "runtime-projection";
      readonly state: DashboardState;
      readonly timestamp: string;
    }
  | {
      readonly type: "stealth-projection";
      readonly projection: StealthOrdersProjection;
    }
  | { readonly type: "ticker"; readonly notification: TickerNotificationParams }
  | { readonly type: "spread"; readonly notification: SpreadNotificationParams }
  | { readonly type: "select-order"; readonly clientOrderId: string }
  | { readonly type: "set-view"; readonly view: ConsoleView }
  | { readonly type: "set-strategy-scope"; readonly scope: StrategyScope }
  | { readonly type: "set-strategy-query"; readonly query: string }
  | { readonly type: "protocol-issue"; readonly issue: string | null };

const ACTIVE_STATUSES = new Set([
  "HIDDEN",
  "PENDING",
  "TRIGGERED",
  "REVEALED",
]);

const EMPTY_REPRICING_STATS = {
  active_repricing_count: 0,
  total_reprices_executed: 0,
  breakdown_by_source: {
    last_trade: 0,
    midpoint: 0,
    top_of_book: 0,
  },
} as const;

export function createInitialConsoleState(): ConsoleState {
  return {
    connection: {
      phase: "connecting",
      detail: "Opening the operator session",
      attempt: 0,
      lastMessageAt: null,
      retryAt: null,
    },
    capabilities: null,
    products: null,
    runtime: null,
    dashboard: null,
    stealth: null,
    market: {},
    marketOrder: [],
    serverTime: null,
    selectedOrderId: null,
    view: "overview",
    strategyScope: "active",
    strategyQuery: "",
    protocolIssue: null,
  };
}

function boundedDashboard(state: DashboardState): DashboardState {
  return {
    ...state,
    logs: state.logs.slice(-MAX_CLIENT_LOGS),
  };
}

function isActiveOrder(order: OperatorStealthOrder): boolean {
  return order.status !== undefined && ACTIVE_STATUSES.has(order.status);
}

function chooseSelection(
  orders: Readonly<Record<string, OperatorStealthOrder>>,
  current: string | null,
): string | null {
  if (current !== null && orders[current] !== undefined) {
    return current;
  }

  const values = Object.values(orders);
  const activeRoot = values.find(
    (order) => order.parent_client_order_id == null && isActiveOrder(order),
  );
  if (activeRoot !== undefined) {
    return activeRoot.client_order_id;
  }
  const activeOrder = values.find(isActiveOrder);
  if (activeOrder !== undefined) {
    return activeOrder.client_order_id;
  }
  const root = values.find((order) => order.parent_client_order_id == null);
  return root?.client_order_id ?? values[0]?.client_order_id ?? null;
}

function runtimeFromResult(result: RuntimeStatusResult): RuntimeStatus {
  return {
    engine_state: result.engine_state,
    is_admitting: result.is_admitting,
    is_stopping: result.is_stopping,
    startup_pause_pending: result.startup_pause_pending,
    inflight: result.inflight,
    total_inflight: result.total_inflight,
    lifecycle_delivery: result.lifecycle_delivery,
    timestamp: result.timestamp,
  };
}

function updateMarket(
  state: ConsoleState,
  observation: MarketObservation,
): Pick<ConsoleState, "market" | "marketOrder"> {
  const alreadyPresent = state.market[observation.productId] !== undefined;
  let market: Readonly<Record<string, MarketObservation>> = {
    ...state.market,
    [observation.productId]: observation,
  };
  const marketOrder = alreadyPresent
    ? [...state.marketOrder]
    : [...state.marketOrder, observation.productId];

  while (marketOrder.length > MAX_MARKET_PRODUCTS) {
    const expiredProductId = marketOrder.shift();
    if (expiredProductId !== undefined) {
      market = Object.fromEntries(
        Object.entries(market).filter(
          ([productId]) => productId !== expiredProductId,
        ),
      );
    }
  }
  return { market, marketOrder };
}

function seedMarketMetrics(
  state: ConsoleState,
  dashboard: DashboardState,
): Pick<ConsoleState, "market" | "marketOrder"> {
  let marketState = {
    market: state.market,
    marketOrder: state.marketOrder,
  };
  for (const [productId, metric] of Object.entries(dashboard.market_metrics)) {
    marketState = updateMarket(
      { ...state, ...marketState },
      {
        productId,
        sourceProductId: productId,
        price: metric.price,
        price24h: null,
        bid: marketState.market[productId]?.bid ?? null,
        ask: marketState.market[productId]?.ask ?? null,
        mid: marketState.market[productId]?.mid ?? null,
        observedAt: metric.as_of * 1000,
      },
    );
  }
  return marketState;
}

export function reduceConsoleState(
  state: ConsoleState,
  action: ConsoleAction,
): ConsoleState {
  switch (action.type) {
    case "connection":
      return { ...state, connection: action.connection };
    case "message-observed":
      return {
        ...state,
        connection: {
          ...state.connection,
          lastMessageAt: action.observedAt,
        },
      };
    case "bootstrap": {
      const dashboard = boundedDashboard(action.result.dashboard_state);
      const marketState = seedMarketMetrics(state, dashboard);
      return {
        ...state,
        capabilities: action.result.capabilities,
        products: action.result.products,
        runtime: action.result.runtime,
        dashboard,
        stealth: action.result.stealth_orders,
        serverTime: action.result.server_time,
        selectedOrderId: chooseSelection(
          action.result.stealth_orders.orders,
          state.selectedOrderId,
        ),
        protocolIssue: null,
        ...marketState,
      };
    }
    case "runtime-status":
      return {
        ...state,
        runtime: runtimeFromResult(action.result),
      };
    case "runtime-projection": {
      const dashboard = boundedDashboard(action.state);
      const stealth: StealthOrdersProjection = {
        orders: dashboard.stealth_orders,
        repricing_stats:
          state.stealth?.repricing_stats ?? EMPTY_REPRICING_STATS,
        timestamp: action.timestamp,
      };
      const marketState = seedMarketMetrics(state, dashboard);
      return {
        ...state,
        dashboard,
        runtime: dashboard.engine_status,
        stealth,
        selectedOrderId: chooseSelection(
          stealth.orders,
          state.selectedOrderId,
        ),
        ...marketState,
      };
    }
    case "stealth-projection":
      return {
        ...state,
        stealth: action.projection,
        selectedOrderId: chooseSelection(
          action.projection.orders,
          state.selectedOrderId,
        ),
      };
    case "ticker": {
      const ticker = action.notification.ticker;
      const current = state.market[ticker.product_id];
      const marketState = updateMarket(state, {
        productId: ticker.product_id,
        sourceProductId: ticker.source_product_id,
        price: ticker.price,
        price24h: ticker.price_24h ?? null,
        bid: current?.bid ?? null,
        ask: current?.ask ?? null,
        mid: current?.mid ?? null,
        observedAt: ticker.cb_time_ms ?? ticker.server_time_ms,
      });
      return { ...state, ...marketState };
    }
    case "spread": {
      let nextState = state;
      for (const spread of action.notification.spreads) {
        const current = nextState.market[spread.product_id];
        const marketState = updateMarket(nextState, {
          productId: spread.product_id,
          sourceProductId: spread.source_product_id,
          price: current?.price ?? spread.mid,
          price24h: current?.price24h ?? null,
          bid: spread.bid,
          ask: spread.ask,
          mid: spread.mid,
          observedAt: Date.parse(action.notification.timestamp),
        });
        nextState = { ...nextState, ...marketState };
      }
      return nextState;
    }
    case "select-order":
      return state.stealth?.orders[action.clientOrderId] === undefined
        ? state
        : { ...state, selectedOrderId: action.clientOrderId };
    case "set-view":
      return { ...state, view: action.view };
    case "set-strategy-scope":
      return { ...state, strategyScope: action.scope };
    case "set-strategy-query":
      return { ...state, strategyQuery: action.query };
    case "protocol-issue":
      return { ...state, protocolIssue: action.issue };
  }
}

export type ConsoleListener = (state: ConsoleState) => void;

export class ConsoleStore {
  readonly #listeners = new Set<ConsoleListener>();
  #state: ConsoleState;

  public constructor(initialState: ConsoleState = createInitialConsoleState()) {
    this.#state = initialState;
  }

  public getState(): ConsoleState {
    return this.#state;
  }

  public dispatch(action: ConsoleAction): void {
    const nextState = reduceConsoleState(this.#state, action);
    if (nextState === this.#state) {
      return;
    }
    this.#state = nextState;
    for (const listener of this.#listeners) {
      listener(nextState);
    }
  }

  public subscribe(listener: ConsoleListener): () => void {
    this.#listeners.add(listener);
    return () => {
      this.#listeners.delete(listener);
    };
  }
}
