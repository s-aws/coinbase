import "./styles.css";

import { ConsoleStore } from "./console-state";
import {
  buildOperatorWebSocketUrl,
  OperatorSession,
} from "./protocol/session";
import { OperatorConsoleView } from "./view";
import { buildOperatorConsoleViewModel } from "./view-model";

const root = document.querySelector<HTMLElement>("#app");

if (root === null) {
  throw new Error("Operator console mount point is missing");
}

const store = new ConsoleStore();
const view = new OperatorConsoleView(root, {
  onSelectOrder: (clientOrderId) => {
    store.dispatch({ type: "select-order", clientOrderId });
  },
  onViewChange: (nextView) => {
    store.dispatch({ type: "set-view", view: nextView });
    const nextHash = nextView === "strategies" ? "#strategies" : "#overview";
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

const render = (): void => {
  view.scheduleRender(buildOperatorConsoleViewModel(store.getState()));
};

store.subscribe(render);

if (window.location.hash === "#strategies") {
  store.dispatch({ type: "set-view", view: "strategies" });
}
view.renderImmediately(buildOperatorConsoleViewModel(store.getState()));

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

window.addEventListener("hashchange", () => {
  store.dispatch({
    type: "set-view",
    view: window.location.hash === "#strategies" ? "strategies" : "overview",
  });
});

window.addEventListener("beforeunload", () => {
  session.stop();
  view.destroy();
});

session.start();
