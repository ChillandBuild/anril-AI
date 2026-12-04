"use client";

import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { businessLinesApi, type BusinessLine } from "@/lib/businessLinesApi";

const CHIP = "inline-flex max-w-[9rem] shrink-0 items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-[10.5px] font-bold leading-4 text-primary";

/** The chip's text. A lead with no business (or an archived one, which the AI treats the same way)
 *  has not picked yet: that is not "Shared", which is a label for content, not for a customer. */
export function leadBusinessLabel(value: string | null | undefined, lines: BusinessLine[]): string {
  const line = value ? lines.find((l) => l.id === value) : undefined;
  return line ? line.name : "Not picked yet";
}

/** Which business this chat is about. Staff who can manage leads get a small menu to change it. */
export function LeadBusinessChip({
  leadId,
  value,
  lines,
  shown,
  canEdit,
  onChanged,
}: {
  leadId: string;
  value: string | null | undefined;
  lines: BusinessLine[];
  shown: boolean;
  canEdit: boolean;
  onChanged: (id: string | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  if (!shown) return null;
  const label = leadBusinessLabel(value, lines);
  if (!canEdit) return <span className={CHIP} title="Business">{label}</span>;

  const current = value && lines.some((l) => l.id === value) ? value : null;

  async function pick(id: string | null) {
    setOpen(false);
    if (id === current || busy) return;
    setBusy(true);
    try {
      await businessLinesApi.setLeadLine(leadId, id);
      onChanged(id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not change the business");
    } finally {
      setBusy(false);
    }
  }

  const options: { id: string | null; name: string }[] = [
    { id: null, name: "Shared (all businesses)" },
    ...lines.map((l) => ({ id: l.id, name: l.name })),
  ];

  return (
    <span ref={ref} className="relative inline-flex shrink-0">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={busy}
        aria-haspopup="menu"
        aria-expanded={open}
        title="Business: tap to change"
        className={cn(CHIP, "hover:bg-primary/20 disabled:opacity-60")}
      >
        <span className="truncate">{label}</span>
        <ChevronDown size={11} aria-hidden />
      </button>
      {open && (
        <div role="menu" className="absolute left-0 top-full z-30 mt-1 min-w-[12rem] rounded-xl border border-[#e2e8f0] bg-white py-1 shadow-lg">
          {options.map((o) => (
            <button
              key={o.id ?? "shared"}
              type="button"
              role="menuitemradio"
              aria-checked={o.id !== null && o.id === current}
              onClick={() => void pick(o.id)}
              className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-[#334155] hover:bg-slate-50"
            >
              <span className="w-3.5 shrink-0">{o.id !== null && o.id === current && <Check size={13} aria-hidden />}</span>
              <span className="truncate">{o.name}</span>
            </button>
          ))}
        </div>
      )}
    </span>
  );
}
