"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Loader2, X } from "lucide-react";
import { SwitchPill } from "@/components/ui/controls";
import { attendance } from "@/lib/staffAttendance";
import { cn } from "@/lib/utils";

/* The pieces every Staff Attendance screen is made of. */

export function Card({ title, note, right, children, className }: { title?: ReactNode; note?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("rounded-card bg-surface p-4 shadow-card ring-1 ring-[#c4c7c7]/15 sm:p-5", className)}>
      {title || right ? (
        <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            {title ? <h2 className="font-display text-base font-bold text-ink">{title}</h2> : null}
            {note ? <p className="mt-1 text-sm text-ink-muted">{note}</p> : null}
          </div>
          {right}
        </div>
      ) : null}
      {children}
    </section>
  );
}

/** The state of a screen before it can be drawn: loading, or what went wrong with a "Try again". */
export function NotYet({ error, onRetry }: { error: string | null; onRetry: () => void }) {
  if (!error) {
    return (
      <p className="flex items-center justify-center gap-2 p-10 text-sm text-ink-muted" role="status">
        <Loader2 size={16} className="animate-spin" aria-hidden /> Loading
      </p>
    );
  }
  return (
    <Card className="text-center">
      <p className="text-sm text-ink" role="alert">{error}</p>
      <button type="button" onClick={onRetry} className="btn-primary mt-4 justify-center">Try again</button>
    </Card>
  );
}

const TONE: Record<string, string> = {
  present: "badge-green", late: "badge-yellow", absent: "badge-red", offwork: "badge-violet", leave: "badge-blue", off: "badge-gray",
  holiday: "badge-gray", notyet: "badge-gray", good: "badge-green", bad: "badge-red", wait: "badge-yellow",
  approved: "badge-green", rejected: "badge-red", cancelled: "badge-gray", pending: "badge-yellow", needs_review: "badge-yellow", ok: "badge-green",
};

/** kind: a day's status, a review or a decision, as views.py names it. */
export function Badge({ kind = "", children }: { kind?: string; children: ReactNode }) {
  return <span className={cn("badge whitespace-nowrap", TONE[kind] ?? "badge-gray")}>{children}</span>;
}

/** A table that scrolls sideways inside its card on a phone. head: the column titles. */
export function Table({ head, children, minWidth = 640 }: { head: ReactNode[]; children: ReactNode; minWidth?: number }) {
  return (
    <div className="-mx-4 overflow-x-auto px-4 sm:-mx-5 sm:px-5">
      <table className="w-full border-collapse text-left text-sm" style={{ minWidth }}>
        <thead>
          <tr className="border-b border-border text-xs text-ink-muted">
            {head.map((h, i) => <th key={i} scope="col" className="whitespace-nowrap py-2 pr-4 font-semibold">{h}</th>)}
          </tr>
        </thead>
        <tbody className="[&>tr]:border-b [&>tr]:border-border-subtle [&>tr:last-child]:border-0 [&_td]:py-2.5 [&_td]:pr-4 [&_td]:align-top">
          {children}
        </tbody>
      </table>
    </div>
  );
}

/** "1 day", "3 days". */
export const days = (n: number) => (n === 1 ? "1 day" : `${n} days`);

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-ink-muted">{children}</p>;
}

export function Field({ label, hint, children, className }: { label: string; hint?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <label className={cn("block text-sm", className)}>
      <span className="mb-1 block font-semibold text-ink">{label}</span>
      {children}
      {hint ? <span className="mt-1 block text-xs text-ink-muted">{hint}</span> : null}
    </label>
  );
}

/** A selfie needs the login, so it can't be a plain <img src>. */
export function Selfie({ id, className, alt = "Selfie" }: { id: number; className?: string; alt?: string }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let gone = false;
    let made: string | null = null;
    setSrc(null);
    setFailed(false);
    attendance.selfie(id).then(
      (address) => {
        if (gone) return URL.revokeObjectURL(address);
        made = address;
        setSrc(address);
      },
      () => !gone && setFailed(true),
    );
    return () => {
      gone = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [id]);

  if (failed) return <span className="text-xs text-ink-muted">No photo</span>;
  // eslint-disable-next-line @next/next/no-img-element -- a blob address: next/image can't load it
  return src ? <img src={src} alt={alt} className={className} /> : <span className={cn("inline-block animate-pulse bg-surface-mid", className)} />;
}

/** A small selfie that opens larger. what: "Asha, check-in 09:02 AM". */
export function SelfieButton({ id, what }: { id: number; what: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-label={`Open the selfie: ${what}`} className="block h-14 w-14 overflow-hidden rounded-xl border border-border">
        <Selfie id={id} alt="" className="h-14 w-14 object-cover" />
      </button>
      {open ? <SelfieDialog id={id} what={what} onClose={() => setOpen(false)} /> : null}
    </>
  );
}

function SelfieDialog({ id, what, onClose }: { id: number; what: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal?.(); // the browser keeps the focus inside, closes on Escape and gives the focus back
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-label={`Selfie: ${what}`}
      onClose={onClose}
      onClick={(e) => e.target === e.currentTarget && onClose()}
      className="w-[min(28rem,calc(100vw-2rem))] rounded-card bg-white p-4 text-left shadow-xl backdrop:bg-black/50"
    >
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className="text-sm font-semibold text-ink">{what}</p>
        <button type="button" onClick={onClose} aria-label="Close" className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-surface-mid">
          <X size={18} aria-hidden />
        </button>
      </div>
      <Selfie id={id} alt={`Selfie: ${what}`} className="block max-h-[70dvh] min-h-40 w-full rounded-xl object-contain" />
    </dialog>
  );
}

/** One on / off setting: what it is called, what it does, the switch. */
export function SwitchRow({ label, note, on, onChange, loading, disabled }: {
  label: string;
  note?: ReactNode;
  on: boolean;
  onChange: (on: boolean) => void;
  loading?: boolean;
  disabled?: boolean;
}) {
  return (
    <div className="flex min-h-12 items-center justify-between gap-4 border-b border-border-subtle py-3 last:border-0">
      <div className="min-w-0 text-sm">
        <p className="font-semibold text-ink">{label}</p>
        {note ? <p className="mt-0.5 text-xs text-ink-muted">{note}</p> : null}
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <span aria-hidden className="w-6 text-right text-xs font-semibold text-ink-muted">{on ? "On" : "Off"}</span>
        <SwitchPill on={on} onChange={onChange} loading={loading} disabled={disabled} aria-label={label} />
      </div>
    </div>
  );
}
