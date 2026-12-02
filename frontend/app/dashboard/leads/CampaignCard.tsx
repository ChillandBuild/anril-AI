"use client";

import { useMemo, useState } from "react";
import { ChevronDown } from "lucide-react";
import { toast } from "sonner";
import { api, type CampaignBroadcastOption, type CampaignFollowUp, type CustomerGroup, type WabaTemplate } from "@/lib/api";
import { SwitchPill } from "@/components/ui/controls";
import { cn } from "@/lib/utils";
import CampaignHistory from "./CampaignHistory";
import { CampaignWhoExtra, campaignExtraRows } from "./CampaignWho";
import { EditLadder, ReadLadder } from "./LeadReplyLadder";
import { EditWho, ReadWho, type FormOption } from "./LeadReplyWho";
import {
  campaignDraftFrom,
  campaignDraftToBody,
  campaignProblem,
  originFor,
  type CampaignDraft,
} from "./campaignLogic";
import { placeholderCount } from "./leadReplyLogic";

const HEADER_BTN = "h-7 rounded-lg px-2.5 text-[13px] font-semibold disabled:cursor-not-allowed disabled:opacity-40";

/** One follow-up. `fu` is null for a brand-new draft that has not been saved yet. */
export default function CampaignCard({
  fu,
  seed,
  templates,
  groups,
  forms,
  broadcasts,
  canManage,
  onSaved,
  onRemoved,
}: {
  fu: CampaignFollowUp | null;
  seed: CampaignDraft;
  templates: WabaTemplate[];
  groups: CustomerGroup[];
  forms: FormOption[];
  broadcasts: CampaignBroadcastOption[];
  canManage: boolean;
  onSaved: (saved: CampaignFollowUp) => void;
  /** The saved follow-up was deleted, or the unsaved draft was thrown away. */
  onRemoved: () => void;
}) {
  const [draft, setDraft] = useState<CampaignDraft>(() => (fu ? campaignDraftFrom(fu) : seed));
  const [editing, setEditing] = useState(fu === null);
  const [open, setOpen] = useState(fu === null);
  const [histOpen, setHistOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const varCounts = useMemo(() => new Map(templates.map((t) => [t.name, placeholderCount(t.body_text)])), [templates]);
  const varsFor = (name: string) => ((varCounts.get(name) ?? 0) === 0 ? [] : ["name"]);

  // The picker lists the newest 100 broadcasts; an older one this follow-up already uses stays in it.
  const pickable =
    fu && !broadcasts.some((b) => b.id === fu.broadcast_id)
      ? [{ id: fu.broadcast_id, label: fu.broadcast_label ?? "This follow-up's broadcast" }, ...broadcasts]
      : broadcasts;
  const showBody = editing || open;
  const switchChanged = fu !== null && !editing && draft.enabled !== fu.enabled;
  const groupName = groups.find((g) => g.id === draft.groupId)?.name ?? null;
  const origin = originFor(draft.clock, draft.afterDone, draft.steps.length);
  const patch = (p: Partial<CampaignDraft>) => setDraft((d) => ({ ...d, ...p }));

  async function persist(toSave: CampaignDraft) {
    if (!canManage || busy) return;
    const problem = campaignProblem(toSave);
    if (problem) {
      toast.error(problem.message);
      return;
    }
    setBusy(true);
    try {
      const body = campaignDraftToBody(toSave, varsFor);
      const saved = fu ? await api.campaignFollowUps.update(fu.id, body) : await api.campaignFollowUps.create(body);
      setDraft(campaignDraftFrom(saved));
      setEditing(false);
      onSaved(saved);
      toast.success("Follow-up saved");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not save the follow-up");
    } finally {
      setBusy(false);
    }
  }

  function cancelEdit() {
    if (!fu) {
      onRemoved();
      return;
    }
    setDraft(campaignDraftFrom(fu));
    setEditing(false);
  }

  async function remove() {
    if (!fu) {
      onRemoved();
      return;
    }
    if (!canManage || !confirm(`Remove "${fu.name}"? Its history goes too.`)) return;
    try {
      await api.campaignFollowUps.remove(fu.id);
      toast.success("Follow-up removed");
      onRemoved();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not remove the follow-up");
    }
  }

  function toggleOpen() {
    // An unsaved draft stays open until it is saved or cancelled.
    if (!fu && editing) return;
    if (editing) {
      cancelEdit();
      setOpen(false);
      return;
    }
    setOpen((o) => !o);
  }

  function toggleEdit() {
    if (editing) {
      cancelEdit();
      return;
    }
    if (fu) setDraft(campaignDraftFrom(fu));
    setEditing(true);
    setOpen(true);
    setHistOpen(false);
  }

  return (
    <div
      className={cn(
        "rounded-2xl border bg-white transition-opacity",
        editing || histOpen ? "border-primary-300" : "border-border",
        !draft.enabled && "opacity-60",
      )}
    >
      {/* On a phone the name keeps its own row and History / Edit / Remove wrap under it. */}
      <div className="flex flex-wrap items-center justify-between gap-x-2.5 gap-y-1 px-3.5 py-1.5">
        <div className="flex min-w-0 flex-[1_1_240px] items-center gap-2.5">
          <SwitchPill
            size="sm"
            on={draft.enabled}
            onChange={(next) => patch({ enabled: next })}
            disabled={!canManage}
            aria-label={`Turn ${draft.name} ${draft.enabled ? "off" : "on"}`}
          />
          <button
            type="button"
            aria-expanded={showBody}
            onClick={toggleOpen}
            className="flex h-8 min-w-0 flex-1 items-center gap-2 text-left"
          >
            <span className="truncate text-sm font-extrabold">{draft.name || "Untitled follow-up"}</span>
            <ChevronDown size={14} aria-hidden className={cn("shrink-0 text-ink-muted transition-transform", showBody && "rotate-180")} />
          </button>
          {switchChanged && (
            <button
              type="button"
              onClick={() => persist(draft)}
              disabled={busy}
              className="h-7 shrink-0 rounded-lg bg-primary px-2.5 text-xs font-bold text-white hover:bg-primary-900 disabled:opacity-60"
            >
              Save
            </button>
          )}
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          {fu && (
            <button
              type="button"
              aria-expanded={histOpen}
              onClick={() => {
                setHistOpen((h) => !h);
                if (editing) cancelEdit();
              }}
              className={cn(HEADER_BTN, "text-ink-secondary", histOpen && "bg-primary-50")}
            >
              History <span className="font-bold text-ink-muted">{fu.sent_count}</span>
            </button>
          )}
          {canManage && (
            <>
              <button
                type="button"
                aria-expanded={editing}
                onClick={toggleEdit}
                className={cn(HEADER_BTN, "text-ink", editing && "bg-primary-50")}
              >
                Edit
              </button>
              <button type="button" onClick={remove} className={cn(HEADER_BTN, "text-red-600")}>
                Remove
              </button>
            </>
          )}
        </div>
      </div>

      {showBody && (
        <div className="flex flex-wrap items-stretch border-t border-border-subtle">
          <div className="flex min-w-0 flex-[999_1_600px] flex-col gap-2.5 px-[18px] py-3.5">
            {editing ? (
              <EditLadder steps={draft.steps} templates={templates} onChange={(steps) => patch({ steps })} origin={origin} />
            ) : (
              <ReadLadder steps={draft.steps} origin={origin} />
            )}
          </div>
          <div className="flex min-w-0 flex-[1_1_320px] flex-col gap-3 rounded-br-2xl border-border-subtle bg-surface-mid/30 px-[18px] py-3.5 lg:border-l">
            {editing ? (
              <EditWho
                draft={draft}
                groups={groups}
                forms={forms}
                saving={busy}
                onChange={(p) => patch(p)}
                onCancel={cancelEdit}
                onSave={() => persist(draft)}
                extra={<CampaignWhoExtra draft={draft} broadcasts={pickable} onChange={patch} />}
              />
            ) : (
              <ReadWho draft={draft} groupName={groupName} extraRows={campaignExtraRows(fu, draft)} forms={forms} />
            )}
          </div>
        </div>
      )}

      {histOpen && fu && <CampaignHistory followUpId={fu.id} />}
    </div>
  );
}
