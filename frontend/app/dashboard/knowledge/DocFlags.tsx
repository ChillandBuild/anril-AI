"use client";

import { useRouter } from "next/navigation";
import { AlertTriangle } from "lucide-react";
import { cn } from "@/lib/utils";

/** The document fields the background checks add (no AI involved). */
export interface DocFlagFields {
  id: string;
  name: string;
  looks_like_instructions?: boolean | null;
  instruction_lines?: number | null;
  text_truncated?: boolean | null;
  notice?: string | null;
}

export const TRUNCATION_NOTICE = "Only the first 50,000 characters were read; split the file to use the rest";

/** Amber badge shown next to the status badge when a file reads like rules. */
export function InstructionsBadge({ doc, className }: { doc: DocFlagFields; className?: string }) {
  if (!doc.looks_like_instructions) return null;
  return (
    <div
      title="Rules belong in Situations or the Profile; Anril uses files only as reference."
      className={cn(
        "inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-label font-bold uppercase border bg-amber-50 text-amber-700 border-amber-200",
        className,
      )}
    >
      <AlertTriangle size={11} />
      <span>Looks like instructions</span>
    </div>
  );
}

/** Truncation and notice lines for a file card (they only render when the flag is set). */
export function DocNotes({ doc, className }: { doc: DocFlagFields; className?: string }) {
  if (!doc.text_truncated && !doc.notice) return null;
  return (
    <div className={cn("space-y-1", className)}>
      {doc.text_truncated && <p className="text-[11px] text-amber-700">{TRUNCATION_NOTICE}</p>}
      {doc.notice && <p className="text-[11px] text-amber-700">{doc.notice}</p>}
    </div>
  );
}

/**
 * One warning per file that reads like instructions. "Keep it as knowledge" only hides
 * the warning (the parent holds the hidden ids in local state); the badge stays.
 */
export function InstructionsWarnings({
  docs,
  hiddenIds,
  onKeep,
}: {
  docs: DocFlagFields[];
  hiddenIds: Set<string>;
  onKeep: (id: string) => void;
}) {
  const router = useRouter();
  const flagged = docs.filter((d) => d.looks_like_instructions && !hiddenIds.has(d.id));
  if (flagged.length === 0) return null;
  return (
    <div className="space-y-3">
      {flagged.map((doc) => (
        <div
          key={doc.id}
          role="alert"
          className="rounded-2xl border border-amber-200 bg-amber-50/60 p-4 flex flex-col sm:flex-row sm:items-center gap-3"
        >
          <div className="w-9 h-9 shrink-0 rounded-xl bg-amber-100 text-amber-700 flex items-center justify-center">
            <AlertTriangle size={18} />
          </div>
          <div className="min-w-0 flex-1">
            <p className="font-body text-xs font-semibold text-amber-900 break-words">{doc.name}</p>
            <p className="font-body text-xs text-amber-900 mt-0.5 leading-relaxed">
              This file reads like instructions ({doc.instruction_lines ?? 0} lines). Rules belong in Situations or the
              Profile; Anril uses files only as reference.
            </p>
          </div>
          <div className="flex flex-wrap gap-2 shrink-0">
            <button
              type="button"
              onClick={() => router.replace("/dashboard/knowledge?tab=situations", { scroll: false })}
              className="px-3 py-1.5 rounded-lg bg-amber-600 text-white font-label text-xs font-semibold hover:bg-amber-700 transition-colors"
            >
              Open Situations
            </button>
            <button
              type="button"
              onClick={() => onKeep(doc.id)}
              className="px-3 py-1.5 rounded-lg border border-amber-300 bg-white text-amber-900 font-label text-xs font-semibold hover:bg-amber-50 transition-colors"
            >
              Keep it as knowledge
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
