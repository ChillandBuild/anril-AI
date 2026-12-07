import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { waitingText, type CampaignSummary } from "@/lib/voiceCampaigns";
import { campaignBadge } from "@/components/call-iq/BulkCallsResults";

/* Bulk Calls holds every call outside the business's own calling hours. These check the client is told so.
   Times are written in UTC: 15:46 UTC = 9:16 pm IST (when "Myphone" sat on "Calling…"). */
describe("no fixed calling hours in the client", () => {
  it("keeps the 9 am to 9 pm literals out of the Bulk Calls source (each business sets its own hours)", () => {
    const files = ["components/call-iq/BulkCallsKeys.tsx", "components/call-iq/BulkCallsSteps.tsx",
                   "components/call-iq/BulkCallsResults.tsx", "lib/voiceCampaigns.ts"];
    for (const f of files) {
      const text = readFileSync(resolve(__dirname, "..", f), "utf8");
      expect(text, f).not.toMatch(/9 am to 9 pm|9 am and 9 pm|9 am to 8:59 pm|Queue for 9 am|Waiting for 9 am|isCallingHours|nextCallingStartText/);
    }
  });
});

const running = (over: Partial<CampaignSummary> = {}): CampaignSummary => ({
  id: "c1", name: "Myphone", status: "running", stop_reason: null, total_count: 1, audio_seconds: 7,
  caller_id: "917948568665", created_at: "2026-12-02T15:46:13Z", started_at: "2026-12-02T15:46:14Z", finished_at: null,
  counts: { queued: 1, dialing: 0, interested: 0, not_interested: 0, no_answer: 0, cancelled: 0 },
  ...over,
} as CampaignSummary);

describe("the results card while calls are held", () => {
  it("says it is waiting for calling hours and when calls resume (the server's own time)", () => {
    const b = campaignBadge(running({ waiting: { reason: "after_hours", resumes_at: "2026-12-03T09:00:00+05:30" } }));
    expect(b.label).toBe("Waiting for calling hours");
    expect(b.note).toContain("3 Dec, 9:00 am");
    expect(b.note).not.toContain("9 am to 9 pm");
    const ten = waitingText({ reason: "after_hours", resumes_at: "2026-12-03T10:00:00+05:30" });
    expect(ten.note).toContain("3 Dec, 10:00 am");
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
