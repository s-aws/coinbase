import "./styles.css";

import { createFoundationModel } from "./foundation";

const root = document.querySelector<HTMLElement>("#app");

if (root === null) {
  throw new Error("Operator console mount point is missing");
}

const model = createFoundationModel();
const capabilityMarkup = model.capabilities
  .map(
    (capability) => `
      <li>
        <span class="capability-mark" aria-hidden="true"></span>
        <span>${capability}</span>
      </li>
    `,
  )
  .join("");

root.innerHTML = `
  <main class="shell">
    <section class="foundation-card" aria-labelledby="console-title">
      <div class="brand-row">
        <div class="brand-mark" aria-hidden="true">
          <span></span><span></span><span></span>
        </div>
        <p class="eyebrow">${model.eyebrow}</p>
      </div>
      <div class="hero-copy">
        <p class="status-pill">
          <span class="status-dot" aria-hidden="true"></span>
          Production shell online
        </p>
        <h1 id="console-title">${model.title}</h1>
        <p class="summary">${model.summary}</p>
      </div>
      <ul class="capability-list" aria-label="Foundation capabilities">
        ${capabilityMarkup}
      </ul>
      <aside class="safety-note" aria-label="Current scope">
        <span class="safety-icon" aria-hidden="true">i</span>
        <p>
          This shell intentionally exposes no runtime data or trading actions.
          Those controls arrive only with their authoritative projections and
          safety tests.
        </p>
      </aside>
    </section>
  </main>
`;
