import { describe, expect, it } from "vitest";
import {
  CAMPAIGN_STATUS,
  campaignDraftFrom,
  campaignDraftToBody,
  campaignProblem,
  newCampaignDraft,
  originFor,
} from "./campaignLogic";
import type { CampaignFollowUp } from "@/lib/api";

const fu: CampaignFollowUp = {
  id: "fu-1",
  name: "Diwali nudge",
  enabled: true,
  target_segments: ["A", "B"],
  target_sources: ["whatsapp"],
  target_group_id: "grp-9",
  stop_on_booked: false,
  stop_on_lost: true,
  steps: [
    {
      delay_minutes: 120,
      message_type: "text",
      message_content: "Hi again",
      template_name: null,
      template_variables: null,
      fallback_template_name: null,
      fallback_template_variables: null,
    },
  ],
  sent_count: 4,
  created_at: "2026-12-01T00:00:00Z",
  broadcast_id: "bc-1",
  broadcast_label: "Diwali offer",
  clock: "our_last",
  target_form_ids: ["form-7"],
  after_done: "restart",
};

const noVars = () => [] as string[];

describe("campaign draft", () => {
  it("round-trips a campaign follow-up through the draft and back to a body", () => {
    const draft = campaignDraftFrom(fu);
    expect(draft.broadcastId).toBe("bc-1");
    expect(draft.clock).toBe("our_last");
    expect(draft.formIds).toEqual(["form-7"]);
    expect(draft.afterDone).toBe("restart");

    const body = campaignDraftToBody(draft, noVars);
    expect(body).toEqual({
      name: "Diwali nudge",
      enabled: true,
      target_segments: ["A", "B"],
      target_sources: ["whatsapp"],
      target_group_id: "grp-9",
      target_form_ids: ["form-7"],
      stop_on_booked: false,
      stop_on_lost: true,
      steps: fu.steps,
      clock: "our_last",
      broadcast_id: "bc-1",
      after_done: "restart",
    });
  });

  it("starts a new campaign on the both clock with one AI step after 2 hours", () => {
    const draft = newCampaignDraft();
    expect(draft.name).toBe("New campaign follow-up");
    expect(draft.clock).toBe("both");
    expect(draft.formIds).toEqual([]);
    expect(draft.afterDone).toBe("hand_back");
    expect(draft.broadcastId).toBe("");
    expect(draft.steps).toHaveLength(1);
    expect(draft.steps[0]).toMatchObject({ wait: "2", unit: "hours", kind: "ai" });
  });
});

describe("campaign problems", () => {
  it("asks for a broadcast before anything else", () => {
    const draft = newCampaignDraft({ broadcastId: "" });
    expect(campaignProblem(draft)).toEqual({ step: 0, message: "Pick a broadcast" });
  });

  it("passes a draft with a broadcast and valid waits", () => {
    expect(campaignProblem(newCampaignDraft({ broadcastId: "bc-1" }))).toBeNull();
  });
});

describe("the 24-hour rule in a campaign body", () => {
  it("turns a step past 24 hours into a template", () => {
    const draft = newCampaignDraft({
      broadcastId: "bc-1",
      steps: [{ wait: "1", unit: "days", kind: "ai", text: "", template: "promo_x", backup: "" }],
    });
    const body = campaignDraftToBody(draft, () => ["Ravi"]);
    expect(body.steps[0]).toMatchObject({
      delay_minutes: 1440,
      message_type: "template",
      template_name: "promo_x",
      template_variables: ["Ravi"],
    });
  });
});

describe("campaign status labels", () => {
  it("colours read and delivered green, sent grey, not sent orange", () => {
    expect(CAMPAIGN_STATUS.read).toEqual({ label: "Read", cls: "text-emerald-700" });
    expect(CAMPAIGN_STATUS.delivered).toEqual({ label: "Delivered", cls: "text-emerald-700" });
    expect(CAMPAIGN_STATUS.sent).toEqual({ label: "Sent", cls: "text-ink-secondary" });
    expect(CAMPAIGN_STATUS.not_sent).toEqual({ label: "Not sent", cls: "text-orange-700" });
    expect(CAMPAIGN_STATUS.waiting).toEqual({ label: "Waiting", cls: "text-amber-700" });
    expect(CAMPAIGN_STATUS.skipped).toEqual({ label: "Skipped", cls: "text-ink-muted" });
  });
});

describe("originFor", () => {
  it("words the our_last clock around our last message", () => {
    const o = originFor("our_last", "hand_back", 2);
    expect(o.top).toBe("Our last message");
    expect(o.after).toBe("after our last message");
    expect(o.pillAfter).toBe("our last message");
  });
  it("words the last_reply clock around their last reply", () => {
    const o = originFor("last_reply", "hand_back", 2);
    expect(o.top).toBe("Their last reply");
    expect(o.after).toBe("after their last reply");
    expect(o.pillAfter).toBe("their last reply");
  });
  it("words the both clock around whichever came last", () => {
    const o = originFor("both", "restart", 2);
    expect(o.top).toBe("Their last reply or our last message, whichever came last");
    expect(o.after).toBe("after whichever came last");
    expect(o.pillAfter).toBe("whichever came last");
  });
  it("picks the footer by what happens after the last step", () => {
    expect(originFor("last_reply", "hand_back", 3).footer).toBe(
      "After step 3: back to Lead Reply follow-ups. If they reply before that, it starts over at step 1.",
    );
    expect(originFor("both", "hand_back", 3).footer).toBe(
      "After step 3: back to Lead Reply follow-ups. If they reply before that, it starts over at step 1.",
    );
    expect(originFor("our_last", "restart", 3).footer).toBe(
      "After step 3: waits, and starts over at step 1 every time the clock moves.",
    );
  });
});
