import { describe, expect, it } from "vitest";
import {
  fleetWaitingByTenant,
  isOperatorBrainResponse,
  waitingColumnText,
} from "./operatorBrain";

describe("waitingColumnText", () => {
  it("phrases the clients-list column", () => {
    const map = fleetWaitingByTenant([
      { tenant_id: "a", waiting_count: 3 },
      { tenant_id: "b", waiting_count: 0 },
    ]);
    expect(waitingColumnText(map.get("a"))).toBe("3");
    expect(waitingColumnText(map.get("b"))).toBe("None");
    expect(waitingColumnText(map.get("missing"))).toBe("None");
  });
});

describe("isOperatorBrainResponse", () => {
  it("rejects a client-shaped body without the operator blocks", () => {
    const shared = { headline: {}, waiting: {}, inputs: [], handovers: [], status: {} };
    expect(isOperatorBrainResponse(shared)).toBe(false);
    expect(isOperatorBrainResponse({ ...shared, operator_rows: [], history: {}, fallback_signals: {} })).toBe(true);
    expect(isOperatorBrainResponse(null)).toBe(false);
  });
});
