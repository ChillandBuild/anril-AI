"use client";

import { useState } from "react";
import { AlertTriangle, X } from "lucide-react";
import { ConsistencyPanel } from "@/components/ConsistencyPanel";
import { announceApprovalsChanged } from "@/components/brain/approvalsEvent";
import { useConsistencyCount } from "@/hooks/useBrainCount";
import { cn } from "@/lib/utils";

/**
 * "Things that disagree (N)" at the top of the Knowledge page. It opens the consistency panel in a
 * dialog: the lines that disagree with the Services page, and pairs of lines (Profile, files,
 * Situations) that disagree with each other, where the client picks the one to keep.
 */
export default function ThingsThatDisagree({
  canView,
  canManage,
  isOwner,
  className,
}: {
  canView: boolean;
  canManage: boolean;
  isOwner: boolean;
  className?: string;
}) {
  const count = useConsistencyCount(canView);
  const [open, setOpen] = useState(false);
  if (!canView) return null;

  const label = count ? `Things that disagree (${count})` : "Things that disagree";

  return (
    <>
      <div className={className}>
        <button
          type="button"
          onClick={() => setOpen(true)}
          className={cn(
            "inline-flex max-w-full items-center gap-2 rounded-lg border px-3 py-2 font-body text-xs font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
            count
              ? "border-amber-200 bg-amber-50/60 text-ink hover:border-amber-300"
              : "border-surface-mid bg-white text-on-surface-muted hover:bg-surface-low",
          )}
        >
          <AlertTriangle size={14} className={count ? "shrink-0 text-amber-700" : "shrink-0"} aria-hidden />
          <span className="min-w-0 break-words">{label}</span>
        </button>
      </div>

      {open && (
        <div className="fixed inset-0 z-dialog flex items-center justify-center bg-black/50 p-2 backdrop-blur-sm sm:p-4" onClick={() => setOpen(false)}>
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Things that disagree"
            className="flex max-h-[92vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-surface-mid bg-surface shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-surface-mid bg-surface-low/50 px-5 py-3.5">
              <h3 className="font-display text-lg font-bold text-on-surface">Things that disagree</h3>
              <button onClick={() => setOpen(false)} className="rounded-lg p-1.5 text-on-surface-muted hover:bg-surface-mid hover:text-on-surface" aria-label="Close">
                <X size={18} />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto p-5">
              <ConsistencyPanel embedded canManage={canManage} isOwner={isOwner} onChanged={announceApprovalsChanged} />
            </div>
          </div>
        </div>
      )}
    </>
  );
}
