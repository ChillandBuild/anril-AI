import { ChevronDown } from "lucide-react";
import { useState } from "react";
import type { SetupView } from "@/lib/templateSetupApi";
import { STATUS_TEXT } from "./setupDraft";

const DONE = ["APPROVED", "PENDING"];

/** What the owner has turned on, and the message each one needs. */
export function Checklist({ view, onJump }: { view: SetupView; onJump: (key: string) => void }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="rounded-2xl border border-[#e7e2da] bg-white px-5 py-4">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex w-full items-center gap-2.5 text-left">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary-700 text-[13px] font-bold text-white">✓</span>
        <span className="min-w-0 flex-1">
          <span className="block text-base font-bold text-ink">Your checklist</span>
          <span className="block text-xs text-ink-muted">What you have turned on, and the message each one needs</span>
        </span>
        <span className={`rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ${view.todo > 0 ? "bg-red-50 text-red-700" : "bg-emerald-50 text-emerald-700"}`}>
          {view.todo > 0 ? `${view.todo} to do` : "All set"}
        </span>
        <ChevronDown size={16} className={`shrink-0 text-ink-muted transition-transform ${open ? "" : "-rotate-90"}`} aria-hidden="true" />
      </button>
      {open && (
        <div className="mt-2">
          {view.checklist.length === 0 && <p className="border-t border-[#e7e2da] py-3 text-[13px] text-ink-muted">Nothing is turned on that needs a message yet.</p>}
          {view.checklist.map((row) => {
            const todo = row.templates.filter((t) => !DONE.includes(t.status));
            const waiting = row.templates.some((t) => t.status === "PENDING");
            return (
              <div key={row.feature} className="grid items-center gap-2 border-t border-[#e7e2da] py-2.5 sm:grid-cols-[22px_minmax(0,1fr)_minmax(0,1.2fr)_130px] sm:gap-3">
                <span aria-hidden="true" className="text-center">{todo.length ? "❌" : waiting ? "⏳" : "✅"}</span>
                <b className="text-sm text-ink">{row.label}</b>
                <div className="text-[13px] text-ink">
                  {row.templates.map((t) => (
                    <div key={t.key}>
                      {t.title} <span className={`rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${STATUS_TEXT[t.status].cls}`}>{STATUS_TEXT[t.status].label}</span>
                    </div>
                  ))}
                </div>
                <div className="sm:text-right">
                  {todo.length > 0 ? (
                    <button type="button" onClick={() => onJump(todo[0].key)} className="btn-primary text-xs">Set up →</button>
                  ) : waiting ? (
                    <span className="rounded-full bg-amber-50 px-2 py-0.5 text-[11.5px] font-semibold text-amber-700">Waiting for WhatsApp</span>
                  ) : (
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11.5px] font-semibold text-emerald-700">Ready</span>
                  )}
                </div>
              </div>
            );
          })}
          {view.off.length > 0 && (
            <p className="mt-2 border-t border-dashed border-[#e7e2da] pt-2.5 text-[12.5px] text-ink-muted">
              Turned off, nothing needed: {view.off.join(", ")}. Turn one on and it joins this list.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
