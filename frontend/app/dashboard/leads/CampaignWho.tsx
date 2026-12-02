"use client";

import { Select } from "@/components/ui/Select";
import type { CampaignBroadcastOption, CampaignFollowUp } from "@/lib/api";
import type { CampaignDraft } from "./campaignLogic";
import { CLOCK_LABEL, ClockPicker, Segmented } from "./LeadReplyWho";

const LABEL = "font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted";

const AFTER_HINT = {
  hand_back: "One round. When the last step has gone, their next messages go to your Lead Reply follow-ups.",
  restart: "Each time their clock moves (a new message from them, or from us), the steps start again. Lead Reply follow-ups won't reach these people.",
} as const;

/** The campaign-only fields of the Who panel: which broadcast, and what the wait counts from. */
export function CampaignWhoExtra({
  draft,
  broadcasts,
  onChange,
}: {
  draft: CampaignDraft;
  broadcasts: CampaignBroadcastOption[];
  onChange: (patch: Partial<CampaignDraft>) => void;
}) {
  return (
    <>
      <label className="flex flex-col gap-1">
        <span className={LABEL}>Broadcast</span>
        <Select
          aria-label="Broadcast"
          value={draft.broadcastId}
          onChange={(v) => onChange({ broadcastId: v })}
          placeholder="Select a broadcast…"
          className="h-9"
          options={broadcasts.map((b) => ({ value: b.id, label: b.label }))}
        />
      </label>
      <ClockPicker value={draft.clock} onChange={(clock) => onChange({ clock })} />
      <Segmented
        label="After the last step"
        value={draft.afterDone}
        onChange={(afterDone) => onChange({ afterDone })}
        hint={AFTER_HINT[draft.afterDone]}
        options={[
          { value: "hand_back", label: "One round" },
          { value: "restart", label: "Start over each time" },
        ]}
      />
    </>
  );
}

/** The read-only rows shown above the Lead Reply rows. */
export function campaignExtraRows(fu: CampaignFollowUp | null, draft: CampaignDraft): { label: string; value: string }[] {
  return [
    { label: "Broadcast", value: fu?.broadcast_label ?? "—" },
    { label: "Clock starts", value: CLOCK_LABEL[draft.clock] },
    { label: "After the last step", value: draft.afterDone === "hand_back" ? "One round" : "Start over each time" },
  ];
}
