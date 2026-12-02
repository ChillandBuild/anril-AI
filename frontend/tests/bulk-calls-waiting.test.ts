import { describe, expect, it } from "vitest";
import { isCallingHours, nextCallingStartText, waitingText, type CampaignSummary } from "@/lib/voiceCampaigns";
import { campaignBadge } from "@/components/call-iq/BulkCallsResults";

/* Bulk Calls holds every call outside 9 am to 9 pm India time. These check the client is told so.
   Times are written in UTC: 15:46 UTC = 9:16 pm IST (when "Myphone" sat on "Calling…"). */
const at = (iso: string) => new Date(iso);

describe("calling hours on the India clock", () => {
  it.each([
    ["2026-12-02T03:29:00Z", false], // 8:59 am
    ["2026-12-02T03:30:00Z", true],  // 9:00 am
    ["2026-12-02T15:29:00Z", true],  // 8:59 pm
    ["2026-12-02T15:30:00Z", false], // 9:00 pm
  ])("%s -> %s", (iso, want) => expect(isCallingHours(at(iso))).toBe(want));

  it("names when held calls start", () => {
    expect(nextCallingStartText(at("2026-12-02T15:46:00Z"))).toBe("9:00 am tomorrow (3 Dec)");
    expect(nextCallingStartText(at("2026-12-31T16:30:00Z"))).toBe("9:00 am tomorrow (1 Jan)");
    expect(nextCallingStartText(at("2026-12-02T19:00:00Z"))).toBe("9:00 am today"); // 12:30 am on 3 Dec
    expect(nextCallingStartText(at("2026-12-02T09:30:00Z"))).toBeNull();             // 3 pm: calls go out now
  });
});

const running = (over: Partial<CampaignSummary> = {}): CampaignSummary => ({
  id: "c1", name: "Myphone", status: "running", stop_reason: null, total_count: 1, audio_seconds: 7,
  caller_id: "917948568665", created_at: "2026-12-02T15:46:13Z", started_at: "2026-12-02T15:46:14Z", finished_at: null,
  counts: { queued: 1, dialing: 0, interested: 0, not_interested: 0, no_answer: 0, cancelled: 0 },
  ...over,
} as CampaignSummary);

describe("the results card while calls are held", () => {
  it("says it is waiting for 9 am and when calls resume", () => {
    const b = campaignBadge(running({ waiting: { reason: "after_hours", resumes_at: "2026-12-03T09:00:00+05:30" } }));
    expect(b.label).toBe("Waiting for 9 am");
    expect(b.note).toContain("3 Dec, 9:00 am");
    expect(b.cls).toContain("amber");
  });

  it.each([
    ["lines_busy", "Waiting for a free line"],
    ["our_side", "Paused"],
  ] as const)("%s -> %s", (reason, label) => {
    expect(waitingText({ reason, resumes_at: null }).label).toBe(label);
  });

  it("keeps Calling… when nothing holds the calls, or an older backend sends no field", () => {
    expect(campaignBadge(running({ waiting: null })).label).toBe("Calling…");
    expect(campaignBadge(running()).label).toBe("Calling…");
  });
});
