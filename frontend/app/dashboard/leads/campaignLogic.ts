/** Pure helpers for the campaign follow-up builder. Reuses the Lead Reply helpers for everything shared. */
import type { CampaignAfterDone, CampaignClock, CampaignFollowUp, CampaignFollowUpBody, CampaignHistoryRow } from "@/lib/api";
import { draftFromFollowUp, draftToBody, firstProblem, newStep, type DraftProblem, type FollowUpDraft, type LadderOrigin } from "./leadReplyLogic";

export interface CampaignDraft extends FollowUpDraft {
  broadcastId: string;
  clock: CampaignClock;
  afterDone: CampaignAfterDone;
}

/** A new campaign follow-up: one AI step two hours after the lead's last reply, every lead type, both stops on. */
export function newCampaignDraft(seed: Partial<CampaignDraft> = {}): CampaignDraft {
  return {
    name: "New campaign follow-up",
    enabled: true,
    segments: ["A", "B", "C"],
    sources: [],
    groupId: "",
    stopBooked: true,
    stopLost: true,
    steps: [{ ...newStep(), wait: "2", unit: "hours", kind: "ai" }],
    broadcastId: "",
    clock: "last_reply",
    afterDone: "hand_back",
    ...seed,
  };
}

export function campaignDraftFrom(fu: CampaignFollowUp): CampaignDraft {
  return {
    ...draftFromFollowUp(fu),
    broadcastId: fu.broadcast_id,
    clock: fu.clock,
    afterDone: fu.after_done,
  };
}

export function campaignDraftToBody(draft: CampaignDraft, varsFor: (templateName: string) => string[]): CampaignFollowUpBody {
  return {
    ...draftToBody(draft, varsFor),
    broadcast_id: draft.broadcastId,
    clock: draft.clock,
    after_done: draft.afterDone,
  };
}

/** A campaign needs a broadcast before its steps are checked. */
export function campaignProblem(draft: CampaignDraft): DraftProblem | null {
  if (!draft.broadcastId) return { step: 0, message: "Pick a broadcast" };
  return firstProblem(draft);
}

export const CAMPAIGN_STATUS: Record<CampaignHistoryRow["status"], { label: string; cls: string }> = {
  read: { label: "Read", cls: "text-emerald-700" },
  delivered: { label: "Delivered", cls: "text-emerald-700" },
  sent: { label: "Sent", cls: "text-ink-secondary" },
  not_sent: { label: "Not sent", cls: "text-orange-700" },
};

/** The words a campaign ladder uses for "the moment step 1 counts from", the reach note and the footer. */
export function originFor(clock: CampaignClock, afterDone: CampaignAfterDone, stepCount: number): LadderOrigin {
  const fromReply = clock === "last_reply";
  let footer: string;
  if (!fromReply) footer = `Ends after step ${stepCount}. Replies don't restart it.`;
  else if (afterDone === "hand_back")
    footer = `After step ${stepCount}: back to Lead Reply follow-ups. If they reply before that, it starts over at step 1.`;
  else footer = `After step ${stepCount}: waits, and starts over at step 1 every time they write.`;
  return {
    top: fromReply ? "Their last reply (or the broadcast, if they never replied)" : "The broadcast went out",
    after: fromReply ? "after their last reply" : "after the broadcast",
    pillAfter: fromReply ? "their last reply" : "the broadcast",
    backupLabel: "Backup template for everyone else",
    reachNote: fromReply
      ? "People who replied get this. Anyone who never replied gets the backup, or nothing if there is none."
      : "Only people who wrote to you in the last 24 h get this. Everyone else gets the backup, or nothing if there is none.",
    footer,
  };
}
