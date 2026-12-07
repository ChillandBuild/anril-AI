"use client";

import { useEffect, useState } from "react";
import { ArrowRightLeft, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { giveList, moveLeads, stateLabel, type CallList, type LiveIdlePerson, type LivePerson } from "@/lib/callIqApi";
import { cappedText, moveResultText, moveTargets } from "./liveLogic";

const EVENLY = "evenly";

/**
 * Move one person's open leads (`from`), or give a whole Leads to call list (`list`), to someone picked
 * here or share them evenly among the others. Only changes who owns each lead; nobody is messaged.
 */
export function MoveLeadsSheet({
  from, list, people, onClose, onMoved,
}: {
  from?: LiveIdlePerson;
  list?: Pick<CallList, "key" | "label" | "count">;
  people: LivePerson[];
  onClose: () => void;
  onMoved: () => void;
}) {
  const targets = from ? moveTargets(people, from.caller_id) : people;
  const [choice, setChoice] = useState<string>(EVENLY);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ text: string; ok: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      const chosen = choice !== EVENLY;
      const to = chosen ? choice : null;
      const out = list ? await giveList(list.key, to) : from ? await moveLeads(from.caller_id, to) : null;
      if (!out) return;
      setResult({ text: moveResultText(out, chosen) + cappedText(out, !!list), ok: out.moved > 0 });
      if (out.moved > 0) onMoved();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not move the leads. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const option = (value: string, title: string, sub: string) => (
    <label
      key={value}
      className={cn(
        "flex min-h-12 cursor-pointer items-center gap-3 rounded-xl border px-3 py-2",
        choice === value ? "border-primary bg-primary/5" : "border-border hover:border-ink-muted",
      )}
    >
      <input
        type="radio"
        name="move-to"
        value={value}
        checked={choice === value}
        onChange={() => setChoice(value)}
        className="h-4 w-4 shrink-0 accent-primary"
      />
      <span className="min-w-0">
        <span className="block truncate font-label text-sm font-bold text-primary">{title}</span>
        <span className="block truncate font-label text-xs text-ink-secondary">{sub}</span>
      </span>
    </label>
  );

  return (
    <div className="fixed inset-0 z-dialog flex items-end justify-center bg-[#0A1528]/45 sm:items-center sm:p-4" onMouseDown={() => !busy && onClose()}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="move-leads-title"
        onMouseDown={(e) => e.stopPropagation()}
        className="flex max-h-[90vh] w-full min-w-0 flex-col rounded-t-2xl bg-white p-5 shadow-[0_30px_80px_-20px_rgba(10,21,40,0.45)] sm:max-w-[440px] sm:rounded-2xl"
      >
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary-light text-primary">
            <ArrowRightLeft size={18} aria-hidden />
          </div>
          <div className="min-w-0 flex-1">
            <h2 id="move-leads-title" className="truncate font-display text-[17px] font-bold text-[#0A1528]">
              {list ? `Give “${list.label}”` : `Move ${from?.name ?? "their"}’s leads`}
            </h2>
            <p className="mt-0.5 text-[12.5px] leading-snug text-[#64748b]">
              {list
                ? `${list.count === 1 ? "1 lead" : `${list.count} leads`} on this list go`
                : from?.open_leads === 1 ? "1 open lead goes" : `${from?.open_leads ?? 0} open leads go`} to the person you pick. Customers are not messaged.
            </p>
          </div>
          <button type="button" onClick={onClose} disabled={busy} aria-label="Close" className="rounded-lg p-1.5 text-[#64748b] hover:bg-slate-100">
            <X size={18} />
          </button>
        </div>

        {result ? (
          <p role="status" className={cn("mt-4 rounded-xl p-3 font-label text-sm font-bold ring-1",
            result.ok ? "bg-emerald-50 text-emerald-800 ring-emerald-200" : "bg-amber-50 text-amber-900 ring-amber-200")}>
            {result.text}
          </p>
        ) : (
          <fieldset className="mt-4 min-h-0 flex-1 space-y-2 overflow-y-auto">
            <legend className="mb-2 font-label text-[10.5px] font-bold uppercase tracking-[0.08em] text-[#64748b]">Give them to</legend>
            {option(EVENLY, "Share evenly", "Split among everyone free to take leads")}
            {targets.map((p) => option(p.caller_id, p.name, stateLabel(p.state)))}
            {list && choice === EVENLY ? (
              <p className="pt-1 font-label text-xs text-ink-secondary">
                Leads already with someone who can take leads stay with them.
              </p>
            ) : null}
          </fieldset>
        )}
        {error ? <p role="alert" className="mt-3 font-label text-sm text-red-700">{error}</p> : null}

        <div className="mt-4 flex justify-end gap-2">
          {result ? (
            <button type="button" onClick={onClose} className="h-10 rounded-xl bg-primary px-4 text-sm font-bold text-white hover:bg-primary/90">
              Done
            </button>
          ) : (
            <>
              <button type="button" onClick={onClose} disabled={busy} className="h-10 rounded-xl px-4 text-sm font-semibold text-ink-secondary hover:bg-slate-100">
                Cancel
              </button>
              <button type="button" onClick={confirm} disabled={busy} className="h-10 rounded-xl bg-primary px-4 text-sm font-bold text-white hover:bg-primary/90 disabled:opacity-60">
                {busy ? "Moving..." : "Confirm"}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
