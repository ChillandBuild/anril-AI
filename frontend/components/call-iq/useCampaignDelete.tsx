"use client";
import { useEffect, useState } from "react";
import { Loader2, Trash2 } from "lucide-react";
import { ConfirmModal } from "@/components/ConfirmModal";
import { canDelete, deleteQuestion, deleteSkippedText, stillTicked } from "@/lib/bulkCallsActions";
import { errText, voiceCampaigns, type CampaignSummary } from "@/lib/voiceCampaigns";

/** Tick boxes and one Delete for the campaigns list. Render `bar` above the list and `modal` once.
 * Only rows on screen that may be deleted count as ticked, so a refresh or a search never deletes something
 * the person can no longer see. */
export function useCampaignDelete(rows: CampaignSummary[], onDone: () => Promise<unknown> | void) {
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [asking, setAsking] = useState<CampaignSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { setPicked((old) => stillTicked(old, rows)); }, [rows]);

  const deletable = rows.filter(canDelete);
  const ticked = deletable.filter((c) => picked.has(c.id));
  const all = deletable.length > 0 && ticked.length === deletable.length;

  const clear = () => { setPicked(new Set()); setError(null); };
  const toggle = (id: string) => {
    setError(null);
    setPicked((old) => {
      const next = new Set(old);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  };

  async function run() {
    if (!asking) return;
    setBusy(true);
    setError(null);
    try {
      const done = await voiceCampaigns.deleteMany(asking.map((c) => c.id));
      setPicked(new Set());
      setError(deleteSkippedText(done.skipped));
      await onDone();
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
      setAsking(null);
    }
  }

  const bar = deletable.length > 0 && (
    <div className="mt-3 flex min-h-9 flex-wrap items-center justify-between gap-3">
      <label className="flex items-center gap-3 font-label text-sm font-semibold text-on-surface">
        <input
          type="checkbox"
          checked={all}
          ref={(el) => { if (el) el.indeterminate = ticked.length > 0 && !all; }}
          onChange={() => { setError(null); setPicked(new Set(all ? [] : deletable.map((c) => c.id))); }}
          className="h-4 w-4 accent-primary"
        />
        {ticked.length > 0 ? `${ticked.length} selected` : "Select all"}
      </label>
      {ticked.length > 0 && (
        <button type="button" onClick={() => setAsking(ticked)} disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg border border-red-200 px-3 py-1.5 font-label text-xs font-semibold text-red-600 hover:bg-red-50 disabled:opacity-50">
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />} Delete
        </button>
      )}
    </div>
  );

  const question = asking && deleteQuestion(asking);
  const modal = question && (
    <ConfirmModal
      open
      onClose={() => { if (!busy) setAsking(null); }}
      onConfirm={() => void run()}
      title={question.title}
      description={question.description}
      confirmLabel={question.confirmLabel}
      cancelLabel="Go back"
      tone={question.tone}
      loading={busy}
    />
  );

  return { isTicked: (id: string) => ticked.some((c) => c.id === id), toggle, clear, bar, modal, error };
}
