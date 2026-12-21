"use client";

import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import type { OrderStage } from "@/lib/api";
import { SwitchPill } from "@/components/ui/controls";
import { addStage, MAX_STAGES, moveStage, previewWords, STAGE_NAME_MAX, STAGE_WORDS_MAX, stagesProblem } from "./orderStages";

const IDEAS = ["Cutting", "Stitching", "Trial", "Packing", "Preparing", "Repairing", "Printing"];
const ICON = "rounded-lg p-1.5 text-[#64748b] hover:bg-stone-100 disabled:opacity-30";

/** Order settings: the 1 to 6 named steps between the order and Ready. */
export function StagesEditor({ stages, orderNumber, disabled, onChange }: {
  stages: OrderStage[]; orderNumber: string; disabled: boolean; onChange: (next: OrderStage[]) => void;
}) {
  const problem = stagesProblem(stages);
  const used = stages.map((s) => s.name.trim().toLowerCase());
  const change = (i: number, patch: Partial<OrderStage>) => onChange(stages.map((s, n) => (n === i ? { ...s, ...patch } : s)));
  return (
    <div>
      <p className="font-label text-xs font-bold text-[#0A1528]">Work stages</p>
      <p className="text-xs text-on-surface-muted">
        What your shop does between the order and Ready. New orders start at the first stage, without a message. Orders already made keep their stage&apos;s name.
      </p>
      <ol className="mt-2 space-y-2">
        {stages.map((s, i) => (
          <li key={i} className="rounded-xl border border-[#e2e8f0] p-2.5">
            <div className="flex items-center gap-1">
              <span className="w-5 shrink-0 text-center font-label text-xs font-bold text-[#94a3b8]">{i + 1}</span>
              <input value={s.name} onChange={(e) => change(i, { name: e.target.value })} maxLength={STAGE_NAME_MAX}
                aria-label={`Stage ${i + 1} name`} placeholder="Stage name"
                className="h-9 min-w-0 flex-1 rounded-lg border border-[#e2e8f0] px-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-primary-200" />
              <button type="button" className={ICON} disabled={i === 0} aria-label={`Move ${s.name || "stage"} up`}
                onClick={() => onChange(moveStage(stages, i, -1))}><ArrowUp size={14} /></button>
              <button type="button" className={ICON} disabled={i === stages.length - 1} aria-label={`Move ${s.name || "stage"} down`}
                onClick={() => onChange(moveStage(stages, i, 1))}><ArrowDown size={14} /></button>
              <button type="button" className={ICON} disabled={stages.length === 1} aria-label={`Remove ${s.name || "stage"}`}
                onClick={() => onChange(stages.filter((_, n) => n !== i))}><Trash2 size={14} /></button>
            </div>
            <div className="mt-2 flex items-center gap-2 pl-6 text-xs text-[#334155]">
              <SwitchPill size="sm" on={s.tell_customer} disabled={disabled} aria-label={`Tell the customer at ${s.name || `stage ${i + 1}`}`}
                onChange={(on) => change(i, { tell_customer: on })} />
              Tell the customer
            </div>
            {s.tell_customer && (
              <div className="mt-2 pl-6">
                <textarea value={s.message} onChange={(e) => change(i, { message: e.target.value })} maxLength={STAGE_WORDS_MAX} rows={2}
                  aria-label={`Message at ${s.name || `stage ${i + 1}`}`} placeholder="Your own words (optional). Use {order} and {stage}."
                  className="w-full rounded-lg border border-[#e2e8f0] px-2.5 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-primary-200" />
                <p className="mt-1 text-[11px] text-on-surface-muted">
                  {i === 0 ? "Not sent when an order starts, only if staff move it to this stage. They get, once per order:" : "They get, once per order:"}
                </p>
                <p className="mt-1 break-words rounded-lg bg-[#efe7dd] px-2.5 py-2 text-xs text-[#111827]">{previewWords(s, orderNumber)}</p>
              </div>
            )}
          </li>
        ))}
      </ol>
      {stages.length < MAX_STAGES && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          <button type="button" onClick={() => onChange(addStage(stages, ""))}
            className="inline-flex items-center gap-1 rounded-full border border-dashed border-[#cbd5e1] px-3 py-1.5 font-label text-xs font-bold text-[#334155]">
            <Plus size={12} /> Add a stage
          </button>
          {IDEAS.filter((n) => !used.includes(n.toLowerCase())).map((n) => (
            <button key={n} type="button" onClick={() => onChange(addStage(stages, n))}
              className="rounded-full border border-[#e2e8f0] px-3 py-1.5 font-label text-xs font-bold text-[#334155]">
              {n}
            </button>
          ))}
        </div>
      )}
      {stages.some((s) => s.tell_customer) && (
        <p className="mt-2 text-[11px] text-on-surface-muted">
          If they haven&apos;t messaged in 24 hours, the approved &ldquo;Order stage&rdquo; template goes instead. Submit it once in Set up templates.
        </p>
      )}
      {problem && <p role="alert" className="mt-2 text-xs font-semibold text-rose-600">{problem}</p>}
    </div>
  );
}
