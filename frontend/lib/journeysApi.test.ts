import { beforeEach, describe, expect, it, vi } from "vitest";

const apiFetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

import { journeysApi, type JourneyBody } from "./journeysApi";

const BODY: JourneyBody = {
  name: "After the visit",
  trigger: "booking_came",
  trigger_filter: {},
  steps: [],
  stop_on_reply: false,
  stop_on_booked: true,
  stop_on_ordered: false,
  enabled: false,
  priority: "normal",
};

function call(n = 0): [string, RequestInit | undefined] {
  return apiFetchMock.mock.calls[n] as [string, RequestInit | undefined];
}

describe("journeysApi", () => {
  beforeEach(() => apiFetchMock.mockReset().mockResolvedValue({ data: [] }));

  it("lists journeys and unwraps data", async () => {
    apiFetchMock.mockResolvedValue({ data: [{ id: "j1" }] });
    expect(await journeysApi.list()).toEqual([{ id: "j1" }]);
    expect(call()[0]).toBe("/api/v1/journeys");
  });

  it("creates with POST and edits with PATCH", async () => {
    await journeysApi.create(BODY);
    expect(call(0)[0]).toBe("/api/v1/journeys");
    expect(call(0)[1]).toMatchObject({ method: "POST", body: JSON.stringify(BODY) });
    await journeysApi.update("j1", BODY);
    expect(call(1)[0]).toBe("/api/v1/journeys/j1");
    expect(call(1)[1]?.method).toBe("PATCH");
  });

  it("switches on and off with its own call", async () => {
    await journeysApi.setEnabled("j1", false);
    expect(call()[0]).toBe("/api/v1/journeys/j1/enabled");
    expect(call()[1]).toMatchObject({ method: "POST", body: JSON.stringify({ on: false }) });
  });

  it("deletes, reads runs and the report", async () => {
    await journeysApi.remove("j1");
    expect(call(0)).toEqual(["/api/v1/journeys/j1", { method: "DELETE" }]);
    await journeysApi.runs("j1");
    expect(call(1)[0]).toBe("/api/v1/journeys/j1/runs");
    await journeysApi.report("j1");
    expect(call(2)[0]).toBe("/api/v1/journeys/j1/report");
  });

  it("tests on a number and stops one customer's run", async () => {
    await journeysApi.test("j1", "+91 98000 00001");
    expect(call(0)[0]).toBe("/api/v1/journeys/j1/test");
    expect(call(0)[1]).toMatchObject({ method: "POST", body: JSON.stringify({ phone: "+91 98000 00001" }) });
    await journeysApi.stopRun("r1");
    expect(call(1)).toEqual(["/api/v1/journeys/runs/r1/stop", { method: "POST" }]);
  });

  it("reads one customer's journeys and the daily limit", async () => {
    await journeysApi.forLead("l1");
    expect(call(0)[0]).toBe("/api/v1/journeys/for-lead/l1");
    await journeysApi.saveSettings(4);
    expect(call(1)[0]).toBe("/api/v1/journeys/settings");
    expect(call(1)[1]).toMatchObject({ method: "PUT", body: JSON.stringify({ daily_cap: 4 }) });
  });

  it("escapes ids in the path", async () => {
    await journeysApi.report("a/b");
    expect(call()[0]).toBe("/api/v1/journeys/a%2Fb/report");
  });
});
