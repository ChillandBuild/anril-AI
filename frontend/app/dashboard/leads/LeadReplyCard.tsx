"use client";

import { useMemo, useState } from "react";
import { ChevronDown } from "lucide-react";
import { toast } from "sonner";
import { api, type CustomerGroup, type LeadReplyFollowUp, type WabaTemplate } from "@/lib/api";
import { SwitchPill } from "@/components/ui/controls";
import { cn } from "@/lib/utils";
import LeadReplyHistory from "./LeadReplyHistory";
import { EditLadder, ReadLadder } from "./LeadReplyLadder";
import { ClockPicker, EditWho, ReadWho, type FormOption } from "./LeadReplyWho";
import {
  draftFromFollowUp,
  draftToBody,
  firstProblem,
  leadReplyOriginFor,
  placeholderCount,
  type FollowUpDraft,
} from "./leadReplyLogic";

const HEADER_BTN = "h-7 rounded-lg px-2.5 text-[13px] font-semibold disabled:cursor-not-allowed disabled:opacity-40";

/** One follow-up. `fu` is null for a brand-new draft that has not been saved yet. */
export default function LeadReplyCard({
  fu,
  seed,
  templates,
  groups,
  forms,
  canManage,
  onSaved,
  onRemoved,
}: {
  fu: LeadReplyFollowUp | null;
  seed: FollowUpDraft;
  templates: WabaTemplate[];
  groups: CustomerGroup[];
  forms: FormOption[];
  canManage: boolean;
  onSaved: (saved: LeadReplyFollowUp) => void;
  /** The saved follow-up was deleted, or the unsaved draft was thrown away. */
  onRemoved: () => void;
}) {
  const [draft, setDraft] = useState<FollowUpDraft>(() => (fu ? draftFromFollowUp(fu) : seed));
  const [editing, setEditing] = useState(fu === null);
  const [open, setOpen] = useState(fu === null);
  const [histOpen, setHistOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const varCounts = useMemo(() => new Map(templates.map((t) => [t.name, placeholderCount(t.body_text)])), [templates]);
  const varsFor = (name: string) => ((varCounts.get(name) ?? 0) === 0 ? [] : ["name"]);

  const showBody = editing || open;
  const switchChanged = fu !== null && !editing && draft.enabled !== fu.enabled;
  const groupName = groups.find((g) => g.id === draft.groupId)?.name ?? null;
  const patch = (p: Partial<FollowUpDraft>) => setDraft((d) => ({ ...d, ...p }));

  async function persist(toSave: FollowUpDraft) {
    if (!canManage || busy) return;
    const problem = firstProblem(toSave);
    if (problem) {
      toast.error(problem.message);
      return;
    }
    setBusy(true);
    try {
      const body = draftToBody(toSave, varsFor);
      const saved = fu ? await api.leadReplyFollowUps.update(fu.id, body) : await api.leadReplyFollowUps.create(body);
      setDraft(draftFromFollowUp(saved));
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
    setDraft(draftFromFollowUp(fu));
    setEditing(false);
  }

  async function remove() {
    if (!fu) {
      onRemoved();
      return;
    }
    if (!canManage || !confirm(`Remove "${fu.name}"? Its history goes too.`)) return;
    try {
      await api.leadReplyFollowUps.remove(fu.id);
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
    if (fu) setDraft(draftFromFollowUp(fu));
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
              <EditLadder steps={draft.steps} templates={templates} onChange={(steps) => patch({ steps })} origin={leadReplyOriginFor(draft.clock)} />
            ) : (
              <ReadLadder steps={draft.steps} origin={leadReplyOriginFor(draft.clock)} />
            )}
          </div>
          <div className="flex min-w-0 flex-[1_1_320px] flex-col gap-3 rounded-br-2xl border-border-subtle bg-surface-mid/30 px-[18px] py-3.5 lg:border-l">
            {editing ? (
              <EditWho
                draft={draft}
                groups={groups}
                forms={forms}
                saving={busy}
                onChange={patch}
                onCancel={cancelEdit}
                onSave={() => persist(draft)}
                extra={<ClockPicker value={draft.clock} onChange={(clock) => patch({ clock })} />}
              />
            ) : (
              <ReadWho draft={draft} groupName={groupName} forms={forms} />
            )}
          </div>
        </div>
      )}

      {histOpen && fu && <LeadReplyHistory followUpId={fu.id} />}
    </div>
  );
}
