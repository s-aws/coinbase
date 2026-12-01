import { describe, expect, it } from "vitest";

import {
  FOUNDATION_CAPABILITIES,
  createFoundationModel,
} from "../src/foundation";

describe("operator console foundation", () => {
  it("keeps the shell visibly non-operational until later stages", () => {
    const model = createFoundationModel();

    expect(model.status).toBe("foundation_ready");
    expect(model.capabilities).toEqual(FOUNDATION_CAPABILITIES);
    expect(model.summary).toContain("supported legacy pages");
    expect(model.summary).not.toContain("ready to trade");
  });
});
