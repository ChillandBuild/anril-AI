"use client";

import { ArrowRight, Loader2, MessageCircle } from "lucide-react";
import type { OrderDetail } from "@/lib/api";
import { cn } from "@/lib/utils";

/** The order's work stage: a button for the next one, and every stage to pick from. */
export function StageControl({ order, busy, saving, onMove }: {
  order: OrderDetail; busy: boolean; saving: boolean; onMove: (stage: string) => void;
}) {
  const stages = order.settings.stages ?? [];
  const at = order.work_stage;
  const next = at ? at.next : stages[0]?.name;
  return (
    <div className="mt-4 rounded-xl border border-[#e2e8f0] bg-[#f8fafc] p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 break-words text-xs text-on-surface-muted">
          {at ? <>Now at <span className="font-label font-bold text-[#0A1528]">{at.name}</span></> : "Not started yet"}
        </p>
        {next && (
          <button type="button" disabled={busy} onClick={() => onMove(next)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-primary-200 bg-primary-50 px-3 py-1.5 font-label text-xs font-bold text-primary-800 disabled:opacity-50">
            {saving ? <Loader2 size={12} className="animate-spin" /> : <ArrowRight size={12} />} {at ? "Next" : "Start"}: {next}
          </button>
        )}
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label="Move to a stage">
        {stages.map((s) => {
          const here = !!at && at.name.toLowerCase() === s.name.toLowerCase();
          return (
            <button key={s.name} type="button" disabled={busy || here} aria-pressed={here} onClick={() => onMove(s.name)}
              title={s.tell_customer ? "The customer is told, once" : undefined}
              className={cn("inline-flex items-center gap-1 rounded-full border px-2.5 py-1 font-label text-[11px] font-bold",
                here ? "border-primary bg-primary-50 text-primary-800" : "border-[#e2e8f0] bg-white text-[#334155] hover:border-slate-300 disabled:opacity-50")}>
              {s.name} {s.tell_customer && <MessageCircle size={11} aria-label="tells the customer" />}
            </button>
          );
        })}
      </div>
    </div>
  );
}
