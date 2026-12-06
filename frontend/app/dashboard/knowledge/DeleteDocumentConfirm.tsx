"use client";

import { useState } from "react";
import { toast } from "sonner";
import { Loader2, Trash2 } from "lucide-react";
import { api } from "@/lib/api";

interface Props {
  doc: { id: string; name: string };
  onClose: () => void;
  onDeleted: () => void;
}

/** A plain confirm: a file no longer writes into the Profile, so deleting it changes nothing else. */
export default function DeleteDocumentConfirm({ doc, onClose, onDeleted }: Props) {
  const [deleting, setDeleting] = useState(false);

  async function confirm() {
    setDeleting(true);
    try {
      await api.knowledge.deleteDocument(doc.id);
      toast.success(`"${doc.name}" deleted.`);
      onDeleted();
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : "Could not delete this file.");
      setDeleting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-dialog flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm"
      onClick={deleting ? undefined : onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        className="w-full max-w-md rounded-2xl bg-surface p-6 shadow-2xl border border-surface-mid space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="w-12 h-12 rounded-2xl bg-red-50 text-red-600 flex items-center justify-center">
          <Trash2 size={22} />
        </div>
        <div>
          <h3 className="font-display font-bold text-lg text-on-surface">Delete this file?</h3>
          <p className="font-body text-xs text-on-surface-muted mt-1 leading-relaxed break-words">
            Delete <strong className="text-on-surface">{doc.name}</strong>? Anril stops using it right away.
          </p>
        </div>
        <div className="flex flex-col-reverse sm:flex-row sm:justify-end gap-2 pt-2 border-t border-surface-mid/60">
          <button
            type="button"
            onClick={onClose}
            disabled={deleting}
            className="px-4 py-2 rounded-xl border border-surface-mid bg-surface font-label text-xs font-semibold text-on-surface hover:bg-surface-low transition-colors"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={confirm}
            disabled={deleting}
            className="flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl bg-red-600 text-white font-label text-xs font-semibold hover:bg-red-700 disabled:opacity-50 transition-colors shadow-sm"
          >
            {deleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />} Delete
          </button>
        </div>
      </div>
    </div>
  );
}
