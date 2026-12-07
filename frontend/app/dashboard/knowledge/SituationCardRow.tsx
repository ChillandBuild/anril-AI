"use client";

import { useState } from "react";
import { toast } from "sonner";
import { History, Loader2, Pencil, Trash2 } from "lucide-react";
import { api, type SituationCard } from "@/lib/api";
import type { BusinessLine } from "@/lib/businessLinesApi";
import SituationCardForm from "./SituationCardForm";

interface Props {
  card: SituationCard;
  canManage: boolean;
  showLines: boolean;
  lines: BusinessLine[];
  linesEnabled: boolean;
  editing: boolean;
  onEdit: () => void;
  onCancelEdit: () => void;
  onChanged: () => void;
  onHistory: () => void;
}

/** One saved card: WHEN in bold, DO below, a business chip when businesses are on, and the three actions. */
export default function SituationCardRow({ card, canManage, showLines, lines, linesEnabled, editing, onEdit, onCancelEdit, onChanged, onHistory }: Props) {
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);

  async function remove() {
    setDeleting(true);
    try {
      await api.situations.remove(card.id);
      toast.success("Situation deleted.");
      onChanged();
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : "Could not delete this situation.");
      setDeleting(false);
    }
  }

  if (editing) {
    return (
      <li>
        <SituationCardForm
          initial={{ when: card.when, do: card.do, business_line_id: card.business_line_id }}
          submitLabel="Save changes"
          showLines={showLines}
          lines={lines}
          linesEnabled={linesEnabled}
          onCancel={onCancelEdit}
          onSubmit={async (v) => {
            const body: { when?: string; do?: string; business_line_id?: string | null } = {};
            if (v.when !== card.when) body.when = v.when;
            if (v.do !== card.do) body.do = v.do;
            if (v.business_line_id !== card.business_line_id) body.business_line_id = v.business_line_id;
            if (Object.keys(body).length > 0) await api.situations.update(card.id, body);
            toast.success("Saved. Anril will use the change from the next reply.");
            onChanged();
          }}
        />
      </li>
    );
  }

  const btn =
    "inline-flex min-h-8 items-center gap-1 rounded-lg border border-surface-mid bg-white px-2.5 font-label text-[11px] font-semibold text-on-surface hover:bg-surface-low transition-colors";

  return (
    <li className="rounded-2xl border border-surface-mid bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="min-w-0 flex-1 break-words font-body text-sm font-bold text-on-surface">{card.when}</p>
        {showLines && (
          <span className="shrink-0 rounded-md border border-surface-mid bg-surface-low px-2 py-0.5 font-label text-[10px] font-bold uppercase tracking-wide text-on-surface-muted">
            {card.line_name}
          </span>
        )}
      </div>
      <p className="mt-1.5 whitespace-pre-wrap break-words font-body text-sm text-on-surface-muted">{card.do}</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {canManage && !confirming && (
          <>
            <button type="button" onClick={onEdit} className={btn}><Pencil size={12} /> Edit</button>
            <button type="button" onClick={() => setConfirming(true)} className={`${btn} hover:text-red-600`}><Trash2 size={12} /> Delete</button>
          </>
        )}
        {!confirming && <button type="button" onClick={onHistory} className={btn}><History size={12} /> History</button>}
        {confirming && (
          <>
            <span className="font-body text-xs text-on-surface">Delete this situation? Anril stops using it right away.</span>
            <button
              type="button"
              onClick={() => void remove()}
              disabled={deleting}
              className="inline-flex min-h-8 items-center gap-1 rounded-lg bg-red-600 px-3 font-label text-[11px] font-semibold text-white hover:bg-red-700 disabled:opacity-50"
            >
              {deleting && <Loader2 size={11} className="animate-spin" />} Delete
            </button>
            <button type="button" onClick={() => setConfirming(false)} disabled={deleting} className={btn}>Cancel</button>
          </>
        )}
      </div>
    </li>
  );
}
