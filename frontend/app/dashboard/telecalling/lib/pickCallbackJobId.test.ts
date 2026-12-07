import { describe, expect, it } from "vitest";
import type { CallbackJob } from "../types";
import { pickCallbackJobId } from "./pickCallbackJobId";

const job = (id: string, leadId: string, status = "pending"): CallbackJob => ({
  id,
  lead_id: leadId,
  scheduled_for: "2026-12-03T10:00:00+05:30",
  message_preview: null,
  status,
  lead: { id: leadId, name: null, phone: "9840011223", segment: "warm" },
});

describe("pickCallbackJobId", () => {
  it("returns null when no lead is open", () => {
    expect(pickCallbackJobId(null, { leadId: "L1", jobId: "J1" }, [job("J2", "L1")])).toBeNull();
  });
  it("lets a job pinned for the same lead win, even when it is not in today's callbacks", () => {
    expect(pickCallbackJobId("L1", { leadId: "L1", jobId: "J1" }, [])).toBe("J1");
    expect(pickCallbackJobId("L1", { leadId: "L1", jobId: "J1" }, [job("J2", "L1")])).toBe("J1");
  });
  it("ignores a job pinned for another lead", () => {
    expect(pickCallbackJobId("L2", { leadId: "L1", jobId: "J1" }, [])).toBeNull();
    expect(pickCallbackJobId("L2", { leadId: "L1", jobId: "J1" }, [job("J3", "L2")])).toBe("J3");
  });
  it("otherwise takes the first pending today-callback for the lead", () => {
    const list = [job("J4", "L1", "sent"), job("J5", "L1"), job("J6", "L1")];
    expect(pickCallbackJobId("L1", null, list)).toBe("J5");
    expect(pickCallbackJobId("L9", null, list)).toBeNull();
  });
});
