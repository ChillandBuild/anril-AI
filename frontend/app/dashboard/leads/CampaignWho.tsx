"use client";

import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import type { CampaignBroadcastOption, CampaignFollowUp } from "@/lib/api";
import type { CampaignDraft } from "./campaignLogic";

const LABEL = "font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted";

function Segmented<T extends string>({
  label,
  value,
  options,
  hint,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  hint: string;
  onChange: (v: T) => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span className={LABEL}>{label}</span>
      <div role="group" aria-label={label} className="flex gap-0.5 rounded-[10px] border border-border bg-surface-mid p-[3px]">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            onClick={() => onChange(o.value)}
            className={cn(
              "min-h-7 flex-1 rounded-lg px-1.5 py-1 text-xs font-bold leading-tight",
              value === o.value ? "bg-white text-ink shadow-sm" : "text-ink-secondary",
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
      <p className="text-xs text-ink-muted">{hint}</p>
    </div>
  );
}

const CLOCK_HINT = {
  broadcast: "Counts from the moment the broadcast reached each person. Replies don't change it.",
  last_reply: "Counts from their latest message. People who never replied count from the broadcast. A new message starts it over.",
} as const;

const AFTER_HINT = {
  hand_back: "One round. When the last step has gone, their next messages go to your Lead Reply follow-ups.",
  restart: "Every new message starts this ladder again. Lead Reply follow-ups won't reach these people.",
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
      <Segmented
        label="Clock starts"
        value={draft.clock}
        onChange={(clock) => onChange({ clock })}
        hint={CLOCK_HINT[draft.clock]}
        options={[
          { value: "broadcast", label: "When the broadcast was sent" },
          { value: "last_reply", label: "The lead's last reply" },
        ]}
      />
      {draft.clock === "last_reply" && (
        <Segmented
          label="After the last step"
          value={draft.afterDone}
          onChange={(afterDone) => onChange({ afterDone })}
          hint={AFTER_HINT[draft.afterDone]}
          options={[
            { value: "hand_back", label: "Back to Lead Reply" },
            { value: "restart", label: "Start over each time" },
          ]}
        />
      )}
    </>
  );
}

/** The read-only rows shown above the Lead Reply rows. */
export function campaignExtraRows(fu: CampaignFollowUp | null, draft: CampaignDraft): { label: string; value: string }[] {
  const rows = [
    { label: "Broadcast", value: fu?.broadcast_label ?? "—" },
    { label: "Clock starts", value: draft.clock === "broadcast" ? "When the broadcast was sent" : "The lead's last reply" },
  ];
  if (draft.clock === "last_reply") {
    rows.push({ label: "After the last step", value: draft.afterDone === "hand_back" ? "Back to Lead Reply" : "Start over each time" });
  }
  return rows;
}
