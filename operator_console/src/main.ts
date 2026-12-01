import "./styles.css";

import { ConsoleStore, type ConsoleState, type ConsoleView } from "./console-state";
import {
  buildOperatorWebSocketUrl,
  OperatorSession,
} from "./protocol/session";
import { StrategyComposerController } from "./strategy-composer";
import { StrategyComposerView } from "./strategy-composer-view";
import { OperatorConsoleView } from "./view";
import { buildOperatorConsoleViewModel } from "./view-model";

const root = document.querySelector<HTMLElement>("#app");

if (root === null) {
  throw new Error("Operator console mount point is missing");
}

const store = new ConsoleStore();

const session = new OperatorSession({
  url: buildOperatorWebSocketUrl(window.location),
  callbacks: {
    onConnection: (connection) => {
      store.dispatch({ type: "connection", connection });
    },
    onMessageObserved: (observedAt) => {
      store.dispatch({ type: "message-observed", observedAt });
    },
    onBootstrap: (result) => {
      store.dispatch({ type: "bootstrap", result });
    },
    onRuntimeStatus: (result) => {
      store.dispatch({ type: "runtime-status", result });
    },
    onRuntimeProjection: (params) => {
      store.dispatch({
        type: "runtime-projection",
        state: params.state,
        timestamp: params.timestamp,
      });
    },
    onStealthProjection: (projection) => {
      store.dispatch({ type: "stealth-projection", projection });
    },
    onTicker: (notification) => {
      store.dispatch({ type: "ticker", notification });
    },
    onSpread: (notification) => {
      store.dispatch({ type: "spread", notification });
    },
    onProtocolIssue: (issue) => {
      store.dispatch({ type: "protocol-issue", issue });
    },
  },
});

function hashForView(view: ConsoleView): string {
  switch (view) {
    case "strategies":
      return "#strategies";
    case "compose":
      return "#compose";
    case "overview":
      return "#overview";
  }
}

function viewFromHash(hash: string): ConsoleView {
  if (hash === "#strategies") {
    return "strategies";
  }
  if (hash === "#compose") {
    return "compose";
  }
  return "overview";
}

const view = new OperatorConsoleView(root, {
  onSelectOrder: (clientOrderId) => {
    store.dispatch({ type: "select-order", clientOrderId });
  },
  onViewChange: (nextView) => {
    store.dispatch({ type: "set-view", view: nextView });
    const nextHash = hashForView(nextView);
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", nextHash);
    }
  },
  onStrategyScopeChange: (scope) => {
    store.dispatch({ type: "set-strategy-scope", scope });
  },
  onStrategyQueryChange: (query) => {
    store.dispatch({ type: "set-strategy-query", query });
  },
});

const composerRoot = root.querySelector<HTMLElement>("#strategy-composer-root");
if (composerRoot === null) {
  throw new Error("Strategy composer mount point is missing");
}

const composer = new StrategyComposerController(session);
const composerView = new StrategyComposerView(composerRoot, {
  onFieldChange: (field, value) => {
    composer.updateDraftField(field, value);
  },
  onReview: () => {
    void composer.review();
  },
  onSubmit: () => {
    void composer.submitReviewed();
  },
  onResume: () => {
    void composer.resumePartialSpan();
  },
  onEdit: () => {
    composer.editReviewed();
  },
  onStartNew: () => {
    composer.startNew();
  },
});

function updateComposerEnvironment(state: ConsoleState): void {
  const products = state.products;
  const productIds =
    products === null
      ? []
      : [...new Set([...products.derivatives, ...products.spot])];
  composer.updateEnvironment({
    productIds,
    defaultProductId: products?.default_spot_product_id ?? productIds[0] ?? null,
    connectionReady: state.connection.phase === "ready",
    engineState: state.runtime?.engine_state ?? null,
    isAdmitting: state.runtime?.is_admitting ?? false,
  });
}

const renderConsole = (): void => {
  const state = store.getState();
  updateComposerEnvironment(state);
  view.scheduleRender(buildOperatorConsoleViewModel(state));
  composerView.render(composer.getState());
};

store.subscribe(renderConsole);
composer.subscribe((state) => {
  composerView.render(state);
});

const initialView = viewFromHash(window.location.hash);
if (initialView !== "overview") {
  store.dispatch({ type: "set-view", view: initialView });
}
updateComposerEnvironment(store.getState());
view.renderImmediately(buildOperatorConsoleViewModel(store.getState()));
composerView.render(composer.getState());

window.addEventListener("hashchange", () => {
  store.dispatch({
    type: "set-view",
    view: viewFromHash(window.location.hash),
  });
});

window.addEventListener("beforeunload", () => {
  session.stop();
  view.destroy();
});

session.start();
