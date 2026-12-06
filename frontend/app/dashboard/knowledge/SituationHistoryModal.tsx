"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { AlertTriangle, History, Loader2, RotateCcw, X } from "lucide-react";
import { api, type SituationVersion } from "@/lib/api";

function formatWhen(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? ""
    : d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

/** One card's history. Each version shows its WHEN and DO (never the stored raw text). */
export default function SituationHistoryModal({
  itemId,
  canRestore,
  onClose,
  onRestored,
}: {
  itemId: string;
  canRestore: boolean;
  onClose: () => void;
  onRestored: () => void;
}) {
  const [versions, setVersions] = useState<SituationVersion[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [restoringId, setRestoringId] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.situations
      .versions(itemId)
      .then((v) => live && setVersions(v))
      .catch((e: Error) => live && setLoadError(e.message || "Could not load the history."));
    return () => {
      live = false;
    };
  }, [itemId]);

  async function restore(v: SituationVersion) {
    setRestoringId(v.id);
    try {
      await api.situations.restore(v.id);
      toast.success("Restored. Anril will use this version from the next reply.");
      onRestored();
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : "Could not restore this version.");
      setRestoringId(null);
    }
  }

  return (
    <div className="fixed inset-0 z-dialog flex items-center justify-center bg-black/50 p-2 backdrop-blur-sm sm:p-4" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Situation history"
        className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-surface-mid bg-surface shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 border-b border-surface-mid bg-surface-low/50 px-5 py-4">
          <div>
            <p className="flex items-center gap-1.5 font-label text-[11px] font-bold uppercase tracking-wider text-primary">
              <History size={12} /> History
            </p>
            <p className="mt-0.5 font-body text-xs text-on-surface-muted">
              Every change is kept. Restoring saves the old version as a new one, so it can be undone too.
            </p>
          </div>
          <button onClick={onClose} className="rounded-lg p-1.5 text-on-surface-muted hover:bg-surface-mid hover:text-on-surface" aria-label="Close">
            <X size={18} />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">
          {!versions && !loadError && (
            <div className="flex items-center justify-center gap-2 py-12 font-body text-sm text-on-surface-muted">
              <Loader2 size={18} className="animate-spin text-primary" /> Loading history…
            </div>
          )}
          {loadError && (
            <div role="alert" className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3 font-body text-xs text-red-800">
              <AlertTriangle size={14} /> {loadError}
            </div>
          )}
          {versions && versions.length === 0 && <p className="py-10 text-center font-body text-sm text-on-surface-muted">No history yet.</p>}
          {versions && versions.length > 0 && (
            <ol className="space-y-2">
              {versions.map((v, i) => (
                <li key={v.id} className="rounded-xl border border-surface-mid bg-white p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-body text-[11px] text-on-surface-muted">
                      {formatWhen(v.created_at)}
                      {i === 0 && <span className="ml-2 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[9px] font-bold uppercase text-emerald-700">Now</span>}
                    </span>
                    {canRestore && i > 0 && (
                      <button
                        type="button"
                        onClick={() => void restore(v)}
                        disabled={restoringId !== null}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-surface-mid bg-white px-2.5 py-1 font-label text-[11px] font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50"
                      >
                        {restoringId === v.id ? <Loader2 size={11} className="animate-spin" /> : <RotateCcw size={11} />} Restore
                      </button>
                    )}
                  </div>
                  <p className="mt-1.5 break-words font-body text-sm font-semibold text-on-surface">{v.when || "(no WHEN)"}</p>
                  <p className="mt-0.5 whitespace-pre-wrap break-words font-body text-xs text-on-surface-muted">{v.do || "(no DO)"}</p>
                </li>
              ))}
            </ol>
          )}
        </div>
      </div>
    </div>
  );
}
