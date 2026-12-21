import { describe, expect, it } from "vitest";
import { simTimingFromLog, simTimingPayload, simTimingProblem, wrapupSaveError } from "./sim-timing";

const CALL = { call_sid: "4711", duration_seconds: 55, created_at: "2026-12-15T09:35:34.091Z", manual_started_at: null, manual_ended_at: null };

describe("simTimingFromLog", () => {
  it("uses the length the phone app measured, however late the wrap-up is", () => {
    const t = simTimingFromLog(CALL);
    expect(t.measuredSeconds).toBe(55);
    expect(t.startedAt).toBe("2026-12-15T15:05");
  });

  it("keeps a measured zero (nobody picked up)", () => {
    expect(simTimingFromLog({ ...CALL, duration_seconds: 0 }).measuredSeconds).toBe(0);
  });

  it("leaves the end empty when nobody measured the call, instead of guessing now", () => {
    const t = simTimingFromLog({ ...CALL, call_sid: null, duration_seconds: null });
    expect(t).toEqual({ startedAt: "2026-12-15T15:05", endedAt: "", measuredSeconds: null });
  });

  it("keeps times the telecaller typed before", () => {
    const t = simTimingFromLog({
      ...CALL, call_sid: null, duration_seconds: 120,
      manual_started_at: "2026-12-15T09:40:00Z", manual_ended_at: "2026-12-15T09:42:00Z",
    });
    expect(t).toEqual({ startedAt: "2026-12-15T15:10", endedAt: "2026-12-15T15:12", measuredSeconds: null });
  });
});

describe("simTimingPayload", () => {
  it("sends nothing for a measured call, so its real length can't be overwritten", () => {
    expect(simTimingPayload(simTimingFromLog(CALL))).toEqual({});
  });

  it("sends no length when the end is unknown", () => {
    const payload = simTimingPayload({ startedAt: "2026-12-15T15:05", endedAt: "", measuredSeconds: null });
    expect(payload.duration_seconds).toBeUndefined();
    expect(payload.manual_ended_at).toBeUndefined();
  });

  it("sends the typed times as IST", () => {
    expect(simTimingPayload({ startedAt: "2026-12-15T15:05", endedAt: "2026-12-15T15:07", measuredSeconds: null })).toEqual({
      duration_seconds: 120, manual_started_at: "2026-12-15T09:35:00.000Z", manual_ended_at: "2026-12-15T09:37:00.000Z",
    });
  });
});

describe("simTimingProblem", () => {
  it("stops a typed call longer than a day", () => {
    expect(simTimingProblem({ startedAt: "2026-12-15T15:05", endedAt: "2026-12-21T11:31", measuredSeconds: null })).toMatch(/24 hours/);
  });

  it("accepts measured, unknown and normal calls", () => {
    expect(simTimingProblem(simTimingFromLog(CALL))).toBeNull();
    expect(simTimingProblem({ startedAt: "2026-12-15T15:05", endedAt: "", measuredSeconds: null })).toBeNull();
    expect(simTimingProblem({ startedAt: "2026-12-15T15:05", endedAt: "2026-12-15T15:07", measuredSeconds: null })).toBeNull();
  });
});

describe("wrapupSaveError", () => {
  it("shows the server's reason for a 422", () => {
    const text = wrapupSaveError(Object.assign(new Error("Input should be less than or equal to 86400"), { status: 422 }));
    expect(text).toContain("Input should be less than or equal to 86400");
    expect(text).not.toContain("app was updated");
  });

  it("passes other messages through", () => {
    expect(wrapupSaveError(Object.assign(new Error("Pick a date and time."), { status: 400 }))).toBe("Pick a date and time.");
    expect(wrapupSaveError("boom")).toBe("Failed to submit wrap-up");
  });
});
