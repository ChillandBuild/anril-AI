/** Pure helpers for the campaign follow-up builder. Reuses the Lead Reply helpers for everything shared. */
import type { CampaignAfterDone, CampaignFollowUp, CampaignFollowUpBody, CampaignHistoryRow, FollowUpClock } from "@/lib/api";
import {
  CLOCK_AFTER,
  CLOCK_TOP,
  draftFromFollowUp,
  draftToBody,
  firstProblem,
  newStep,
  type DraftProblem,
  type FollowUpDraft,
  type LadderOrigin,
} from "./leadReplyLogic";

/** `clock` comes from FollowUpDraft: a campaign uses the same three clocks as Lead Reply. */
export interface CampaignDraft extends FollowUpDraft {
  broadcastId: string;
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
    clock: "both",
    formIds: [],
    steps: [{ ...newStep(), wait: "2", unit: "hours", kind: "ai" }],
    broadcastId: "",
    afterDone: "hand_back",
    ...seed,
  };
}

export function campaignDraftFrom(fu: CampaignFollowUp): CampaignDraft {
  return {
    ...draftFromFollowUp({ ...fu, target_sources: [], target_form_ids: [] }),
    broadcastId: fu.broadcast_id,
    afterDone: fu.after_done,
  };
}

export function campaignDraftToBody(draft: CampaignDraft, varsFor: (templateName: string) => string[]): CampaignFollowUpBody {
  // Campaign follow-ups have no source or form filter, so those two fields are never sent.
  const { target_sources: noSources, target_form_ids: noForms, ...shared } = draftToBody(draft, varsFor);
  void noSources;
  void noForms;
  return {
    ...shared,
    broadcast_id: draft.broadcastId,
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
  sent_fallback: { label: "Backup sent", cls: "text-emerald-700" },
  not_sent: { label: "Not sent", cls: "text-orange-700" },
  waiting: { label: "Waiting", cls: "text-amber-700" },
  skipped: { label: "Skipped", cls: "text-ink-muted" },
};

const CAMPAIGN_PILL: Record<FollowUpClock, string> = {
  last_reply: "their last reply",
  our_last: "our last message",
  both: "whichever came last",
};

/** The words a campaign ladder uses for "the moment step 1 counts from", the reach note and the footer. */
export function originFor(clock: FollowUpClock, afterDone: CampaignAfterDone, stepCount: number): LadderOrigin {
  const ifTheyReply =
    clock === "our_last" ? "If they reply first, the rest is skipped." : "If they reply before that, it starts over at step 1.";
  const footer =
    afterDone === "hand_back"
      ? `After step ${stepCount}: back to Lead Reply follow-ups. ${ifTheyReply}`
      : `After step ${stepCount}: waits, and starts over at step 1 every time the clock moves.`;
  return {
    top: CLOCK_TOP[clock],
    after: CLOCK_AFTER[clock],
    pillAfter: CAMPAIGN_PILL[clock],
    backupLabel: "Approved message for everyone else",
    reachNote:
      clock === "our_last"
        ? "These people haven't replied, so WhatsApp only allows a template: they get the backup, or nothing if there is none."
        : "People who replied get this. Anyone who never replied gets the backup, or nothing if there is none.",
    footer,
  };
}
