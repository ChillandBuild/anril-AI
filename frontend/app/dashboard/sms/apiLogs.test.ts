import { describe, expect, it } from "vitest";
import { accountDays, accountView, apiOutcome, apiSentCount, isAnrilTag, outcomeCounts, providerTotals, toApiLogRow } from "./apiLogs";

// The operator's reply, as /sms/reports/summary passes it through (10 Dec 2026, live).
const BULK9 = { success: true, data: { sent: 69, delivered: 66, pending: 1, failed: 1, blocked: 1, error: 0 } };

describe("providerTotals", () => {
  it("reads the operator's counts and folds blocked/error into failed", () => {
    expect(providerTotals(BULK9)).toEqual({ sent: 69, delivered: 66, failed: 2, waiting: 1 });
  });
  it("is null when the operator could not be read", () => {
    expect(providerTotals(null)).toBeNull();
    expect(providerTotals({ success: false })).toBeNull();
  });
});

describe("apiSentCount", () => {
  it("is the operator total minus Anril sends and Anril OTP codes", () => {
    const summary = { anril: {}, bulk9: BULK9, error: null, daily: [{ day: "2026-12-10", delivered: 0, failed: 0, waiting: 0, otp: 4 }] };
    expect(apiSentCount(summary, 5)).toBe(60);
  });
  it("never goes below zero and is 0 without operator data", () => {
    expect(apiSentCount({ anril: {}, bulk9: BULK9, error: null }, 500)).toBe(0);
    expect(apiSentCount({ anril: {}, bulk9: null, error: "down" }, 0)).toBe(0);
  });
});

describe("isAnrilTag", () => {
  it("knows Anril's row ids and OTP tags, and nothing else", () => {
    expect(isAnrilTag("0f8e4c1a-2b3d-4e5f-8a9b-0c1d2e3f4a5b")).toBe(true);
    expect(isAnrilTag("otp:0f8e4c1a")).toBe(true);
    expect(isAnrilTag(null)).toBe(false);
    expect(isAnrilTag("")).toBe(false);
    expect(isAnrilTag("TEST-CLIENT-ID")).toBe(false);
  });
});

describe("toApiLogRow", () => {
  // A real 11 Dec 2026 KELIR row (number shortened).
  const raw = {
    request_id: "STG0nBnAcqHjEOo", route: "dlt", sender_id: "KELIR", mobile: 9300008523, status: "Delivered",
    status_description: "Delivered successfully", udf1: null, sent_timestamp: 1796969239, sent_time: "11-12-2026 06:07:19 AM",
    delivery_timestamp: "1796969240",
  };
  it("uses the Unix timestamps, not the UTC sent_time text", () => {
    const row = toApiLogRow(raw, 0);
    expect(row.sentAt).toBe(new Date(1796969239 * 1000).toISOString());
    expect(row.deliveredAt).toBe(new Date(1796969240 * 1000).toISOString());
  });
  it("keeps the number, sender, request id and raw reason, and marks untagged rows as the client's app", () => {
    const row = toApiLogRow(raw, 3);
    expect(row).toMatchObject({ requestId: "STG0nBnAcqHjEOo", mobile: "9300008523", sender: "KELIR", source: "app",
      status: "Delivered", reason: "Delivered successfully" });
    expect(row.key).toBe("STG0nBnAcqHjEOo:9300008523:3");
  });
  it("marks Anril-tagged rows and survives missing times", () => {
    const row = toApiLogRow({ request_id: "SAbc", udf1: "otp:1234", status: "Pending" }, 0);
    expect(row.source).toBe("anril");
    expect(row.sentAt).toBeNull();
    expect(row.deliveredAt).toBeNull();
  });
});

describe("outcomeCounts", () => {
  it("counts each outcome", () => {
    const rows = [
      { outcome: "delivered" }, { outcome: "delivered" }, { outcome: "failed" },
    ] as Parameters<typeof outcomeCounts>[0];
    expect(outcomeCounts(rows)).toEqual({ delivered: 2, failed: 1, waiting: 0 });
  });
});

describe("apiOutcome", () => {
  it("reads the live words in any case", () => {
    expect(apiOutcome("Delivered", "Delivered successfully")).toBe("delivered");
    expect(apiOutcome("DELIVRD", "")).toBe("delivered");
  });
  it("puts every failure word under failed, like the backend's classify()", () => {
    for (const w of ["Failed", "UNDELIV", "Rejected", "Expired", "Blocked", "Error", "DND"]) {
      expect(apiOutcome(w, "")).toBe("failed");
    }
  });
  it("keeps pending and unknown words as waiting", () => {
    expect(apiOutcome("Submitted", "")).toBe("waiting");
    expect(apiOutcome("Sent", "")).toBe("waiting");
    expect(apiOutcome("SomethingNew", "")).toBe("waiting");
  });
  it("lets the status win over the description, and uses the description only when there is no status", () => {
    expect(apiOutcome("Failed", "Delivered successfully")).toBe("failed");
    expect(apiOutcome("", "Delivered successfully")).toBe("delivered");
    expect(apiOutcome("", "")).toBe("waiting");
  });
  it("never reads undelivered as delivered", () => {
    expect(apiOutcome("Undelivered", "")).toBe("failed");
  });
});

describe("apiSentCount with at_operator", () => {
  it("subtracts only Anril SMS the operator accepted, not ones Anril stopped itself", () => {
    // Bulk9 sent 53; Anril has 50 accepted + 10 opted-out failures (anrilSent would be 60).
    const summary = { anril: {}, at_operator: 50, bulk9: { data: { sent: 53 } }, error: null, daily: [] };
    expect(apiSentCount(summary, 60)).toBe(3);
  });
});

const bulk9 = (sent: number, delivered: number, failed = 0, pending = 0) => ({ success: true, data: { sent, delivered, failed, pending, blocked: 0, error: 0 } });
const own = (sent: number, delivered: number, failed = 0) => ({ sent, delivered, failed, pct: sent > 0 ? Math.round((delivered / sent) * 100) : null });

describe("accountView", () => {
  it("counts SMS the client's own app sent (12 Dec 2026, live: the dashboard said 0)", () => {
    const v = accountView({ anril: {}, at_operator: 0, bulk9: bulk9(312, 287, 25), error: null }, own(0, 0));
    expect(v).toEqual({ sent: 312, delivered: 287, failed: 25, pct: 92, fromApp: 312, whole: true });
  });
  it("is Anril's own count, unchanged, for a client who only sends from Anril", () => {
    // 10 handed over by Anril, 2 of them stopped before the operator: the operator knows 8.
    const mine = own(10, 7, 3);
    expect(accountView({ anril: {}, at_operator: 8, bulk9: bulk9(8, 7, 1), error: null }, mine)).toEqual({ ...mine, fromApp: 0, whole: false });
  });
  it("falls back to Anril's own count when the operator did not answer", () => {
    expect(accountView({ anril: {}, at_operator: 4, bulk9: null, error: "down" }, own(4, 4))).toEqual({ ...own(4, 4), fromApp: 0, whole: false });
  });
  it("keeps night-held SMS the operator doesn't list yet, without calling fewer SMS the app's", () => {
    // 10 from the app; 5 sent from Anril at 10 pm and held till 10 am.
    const v = accountView({ anril: {}, at_operator: 5, held_days: { "2026-12-11": 5 }, bulk9: bulk9(10, 10), error: null }, own(5, 0));
    expect(v).toMatchObject({ sent: 15, delivered: 10, fromApp: 10, whole: true });
  });
  it("does not add held SMS twice when the operator already lists them as pending", () => {
    const v = accountView({ anril: {}, at_operator: 5, held_days: { "2026-12-11": 5 }, bulk9: bulk9(15, 10, 0, 5), error: null }, own(5, 0));
    expect(v).toMatchObject({ sent: 15, fromApp: 10 });
  });
  it("shows a scheduled campaign on the day it went out, not as the app's", () => {
    const v = accountView({ anril: {}, at_operator: 1000, bulk9: bulk9(1000, 990, 10), error: null }, own(0, 0));
    expect(v).toMatchObject({ sent: 1000, fromApp: 0, whole: true });
  });
});

describe("accountDays", () => {
  const day = (d: string, delivered = 0, otp = 0) => ({ day: d, delivered, failed: 0, waiting: 0, otp });
  it("uses the operator's count per day and Anril's own for a day it didn't answer", () => {
    const out = accountDays([day("2026-12-10", 2, 3), day("2026-12-11", 1), day("2026-12-12")], [
      { day: "2026-12-10", bulk9: bulk9(69, 65, 4) },
      { day: "2026-12-11", bulk9: null },
    ]);
    expect(out.days).toEqual([
      { day: "2026-12-10", delivered: 65, failed: 4, waiting: 0, otp: 3 },
      day("2026-12-11", 1),
      day("2026-12-12"),
    ]);
    expect(out.missing).toBe(2);
  });
  it("adds night-held SMS the operator doesn't list yet", () => {
    const out = accountDays([day("2026-12-11")], [{ day: "2026-12-11", bulk9: bulk9(10, 9, 0, 1) }], { "2026-12-11": 5 });
    expect(out.days[0]).toMatchObject({ delivered: 9, waiting: 5 });
  });
});
