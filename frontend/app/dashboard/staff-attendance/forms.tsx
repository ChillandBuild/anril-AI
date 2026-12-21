"use client";

import { useEffect, useId, useRef, useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from "react";
import { X } from "lucide-react";
import { ConfirmModal } from "@/components/ConfirmModal";
import { SegmentedControl, type SegmentOption } from "@/components/ui/SegmentedControl";
import type { SelectOption } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { Field } from "./parts";

/* The form pieces of every Staff Attendance screen: dialogs, questions before a change, boxes and choices. */

/** One choice in a list the server sends: an office, a shift, a role. */
export interface Option<V extends string | number = string | number> {
  value: V;
  label: string;
}

/** The server's choices for a <Select>, whose values are text. */
export const options = (list: Option[]): SelectOption[] => list.map((o) => ({ value: String(o.value), label: o.label }));

/** "Saving…" on the pressed button only: busy is the key of the change that runs (useAct). */
export const busyLabel = (busy: string | null, key: string, idle: string, working = "Saving…") => (busy === key ? working : idle);

/** A form on top of the page. It stays open, with everything typed, until the caller takes it away after a good save. */
export function Dialog({ title, note, submit, busy, danger, onSubmit, onClose, children }: {
  title: string; note?: ReactNode; submit: string; busy: boolean; danger?: boolean; children: ReactNode;
  onSubmit: () => void; onClose: () => void;
}) {
  const id = useId();
  const panel = useRef<HTMLFormElement>(null);
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close.current();
    panel.current?.focus();
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      before?.focus?.();
    };
  }, []);

  const send = (e: FormEvent) => {
    e.preventDefault();
    if (!busy) onSubmit();
  };

  return (
    <div className="fixed inset-0 z-dialog flex items-center justify-center bg-black/40 p-3 backdrop-blur-sm">
      <form ref={panel} onSubmit={send} tabIndex={-1} role="dialog" aria-modal="true" aria-labelledby={id}
        className="max-h-[92dvh] w-full max-w-xl overflow-y-auto rounded-card bg-white p-4 shadow-xl focus:outline-none sm:p-6">
        <div className="mb-3 flex items-start justify-between gap-3">
          <h3 id={id} className="font-display text-lg font-bold text-ink">{title}</h3>
          <button type="button" onClick={onClose} aria-label="Close"
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-surface-mid hover:text-ink">
            <X size={18} aria-hidden />
          </button>
        </div>
        {note ? <div className="mb-4 space-y-1 text-sm text-ink-secondary">{note}</div> : null}
        <div className="grid gap-4 sm:grid-cols-2">{children}</div>
        <div className="mt-5 flex justify-end gap-2">
          <button type="button" onClick={onClose} className="btn-ghost min-h-10">Cancel</button>
          <button type="submit" disabled={busy} className={cn("btn-primary min-h-10", danger && "!bg-danger")}>
            {busy ? "Saving…" : submit}
          </button>
        </div>
      </form>
    </div>
  );
}

type InputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "list">;

/** One labelled text, number, date or time box. suggestions: offered while typing. className: of the box; box: of the label. */
export function TextField({ label, hint, value, onChange, suggestions, wide, className, box, ...input }: InputProps & {
  label: string; hint?: ReactNode; value: string | number | null; onChange: (value: string) => void; suggestions?: string[]; wide?: boolean;
  box?: string;
}) {
  const id = useId();
  return (
    <Field label={label} hint={hint} className={cn(wide && "sm:col-span-2", box) || undefined}>
      <input {...input} className={cn("input min-h-10", className)} value={value ?? ""} onChange={(e) => onChange(e.target.value)}
        list={suggestions ? id : undefined} />
      {suggestions ? <datalist id={id}>{suggestions.map((s) => <option key={s} value={s} />)}</datalist> : null}
    </Field>
  );
}

/** 2 to 4 fixed choices. Not inside a <label>: a tap on the label would pick the first one. */
export function Choice<T extends string>({ label, hint, value, options, onChange }: {
  label: string; hint?: ReactNode; value: T; options: SegmentOption<T>[]; onChange: (value: T) => void;
}) {
  return (
    <div className="text-sm sm:col-span-2">
      <span className="mb-1 block font-semibold text-ink">{label}</span>
      <SegmentedControl aria-label={label} value={value} options={options} onChange={onChange} />
      {hint ? <span className="mt-1 block text-xs text-ink-muted">{hint}</span> : null}
    </div>
  );
}

/** One question with one box: the last working day, a team, why a leave is cancelled. */
export function AskDialog({ title, note, field, initial = "", submit, busy, danger, onSave, onClose }: {
  title: string; note?: ReactNode; field: InputProps & { label: string; hint?: ReactNode; suggestions?: string[] };
  initial?: string; submit: string; busy: boolean; danger?: boolean; onSave: (value: string) => void; onClose: () => void;
}) {
  const [value, setValue] = useState(initial);
  return (
    <Dialog title={title} note={note} submit={submit} busy={busy} danger={danger} onSubmit={() => onSave(value)} onClose={onClose}>
      <TextField {...field} wide value={value} onChange={setValue} />
    </Dialog>
  );
}

/** A button in a table row. label: what a screen reader says, as every row has the same words. */
export function RowButton({ label, primary, disabled, onClick, children }: {
  label: string; primary?: boolean; disabled?: boolean; onClick: () => void; children: ReactNode;
}) {
  return (
    <button type="button" aria-label={label} disabled={disabled} onClick={onClick}
      className={cn("min-h-10 whitespace-nowrap disabled:opacity-40", primary ? "btn-primary" : "btn-ghost")}>
      {children}
    </button>
  );
}

export interface Question {
  title: string;
  description: string;
  confirm: string;
  tone?: "danger" | "warning" | "primary";
  /** true: the question stays open, its button working, until run is done; and stays open when run answers null (refused: the
   * reason is shown, Cancel or try again). Else it closes at once and run goes on. */
  wait?: boolean;
  /** The button's text while it waits. */
  working?: string;
  run: () => unknown;
}

/** A question before a change that is hard to undo: ask({...}) opens it, `modal` draws it. loading: a change is running. */
export function useAsk(loading?: boolean): { ask: (q: Question) => void; modal: ReactNode } {
  const [question, setQuestion] = useState<Question | null>(null);
  const confirm = async (q: Question) => {
    if (!q.wait) {
      setQuestion(null);
      void q.run();
    } else if ((await q.run()) !== null) setQuestion((now) => (now === q ? null : now));
  };
  const modal = (
    <ConfirmModal
      open={question !== null}
      onClose={() => setQuestion(null)}
      onConfirm={() => question && void confirm(question)}
      title={question?.title ?? ""}
      description={question?.description ?? ""}
      confirmLabel={question?.confirm}
      tone={question?.tone ?? "warning"}
      loading={loading}
      loadingLabel={question?.working}
    />
  );
  return { ask: setQuestion, modal };
}
