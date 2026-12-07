"use client";

import { useState } from "react";
import { Check, Loader2, X } from "lucide-react";
import { keepBlockedReason, manageBlockedReason, sideLabel } from "./consistencyLogic";
import type { Access, Issue, PairSide } from "./types";
import { CheckTick } from "@/components/ui/controls";

const BUTTON_FOCUS = "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40";

interface PairCardProps {
  issue: Issue;
  access: Access;
  selected: boolean | null;
  isLocked: boolean;
  onToggleSelected: (id: string) => void;
  onFix: (id: string, text?: string, keep?: "a" | "b") => Promise<void>;
  onDismiss: (id: string) => Promise<void>;
}

function Side({
  label,
  side,
  keep,
  issueId,
  blocked,
  busy,
  disabled,
  onKeep,
}: {
  label: string;
  side: PairSide;
  keep: "a" | "b";
  issueId: string;
  blocked: string | null;
  busy: boolean;
  disabled: boolean;
  onKeep: (keep: "a" | "b") => void;
}) {
  const reasonId = `pair-reason-${issueId}-${keep}`;
  return (
    <div className="flex min-w-0 flex-col gap-2 rounded-xl border border-border-subtle bg-surface-low/60 p-3">
      <span className="break-words font-label text-[10px] font-bold uppercase tracking-wider text-amber-700">{label}</span>
      <p className="min-w-0 flex-1 break-words font-body text-sm text-ink">&ldquo;{side.quote}&rdquo;</p>
      {blocked ? (
        <p id={reasonId} className="font-body text-[11px] font-semibold text-ink-muted">{blocked}</p>
      ) : (
        <button
          type="button"
          disabled={disabled}
          onClick={() => onKeep(keep)}
          className={`inline-flex min-h-9 items-center justify-center gap-1.5 self-start rounded-lg bg-primary px-3 py-1.5 font-label text-xs font-semibold text-white transition hover:bg-primary-dark disabled:opacity-50 ${BUTTON_FOCUS}`}
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
          Keep this one
        </button>
      )}
    </div>
  );
}

/** Two lines that disagree with each other: both side by side, the client keeps one. */
export function ConsistencyPairCard({ issue, access, selected, isLocked, onToggleSelected, onFix, onDismiss }: PairCardProps) {
  const [busy, setBusy] = useState<"a" | "b" | "dismiss" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { a, b } = issue;
  const dismissReason = manageBlockedReason(access);
  const isIdle = busy === null && !isLocked;

  async function run(which: "a" | "b" | "dismiss", fn: () => Promise<void>) {
    setBusy(which);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong. Please try again.");
    } finally {
      setBusy(null);
    }
  }

  if (!a || !b) return null;

  return (
    <div className="min-w-0 space-y-2.5 rounded-2xl border border-amber-200 bg-white p-4">
      <div className="flex items-start gap-2.5">
        {selected !== null && (
          <label className="-m-2 flex h-11 w-11 shrink-0 cursor-pointer items-center justify-center">
            <CheckTick
              checked={selected}
              onChange={() => onToggleSelected(issue.id)}
              disabled={isLocked}
              aria-label={`Select: ${issue.topic}`}
              size="sm"
            />
          </label>
        )}
        <span className="min-w-0 flex-1 break-words font-label text-[10px] font-bold uppercase tracking-wider text-amber-700">
          Two lines disagree
        </span>
      </div>

      <p className="break-words font-label text-sm font-semibold text-ink">{issue.topic}</p>
      <p className="font-body text-xs text-ink-secondary">Pick the line that is right. Anril rewrites the other one to match it.</p>

      <div className="grid gap-2.5 sm:grid-cols-2">
        <Side
          label={sideLabel(a)}
          side={a}
          keep="a"
          issueId={issue.id}
          blocked={keepBlockedReason(issue, "a", access)}
          busy={busy === "a"}
          disabled={!isIdle}
          onKeep={(keep) => void run(keep, () => onFix(issue.id, undefined, keep))}
        />
        <Side
          label={sideLabel(b)}
          side={b}
          keep="b"
          issueId={issue.id}
          blocked={keepBlockedReason(issue, "b", access)}
          busy={busy === "b"}
          disabled={!isIdle}
          onKeep={(keep) => void run(keep, () => onFix(issue.id, undefined, keep))}
        />
      </div>

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          disabled={!isIdle || dismissReason !== null}
          onClick={() => void run("dismiss", () => onDismiss(issue.id))}
          className={`inline-flex min-h-9 items-center gap-1.5 rounded-lg px-3 py-1.5 font-label text-xs font-semibold text-ink-muted transition hover:text-ink disabled:opacity-50 ${BUTTON_FOCUS}`}
        >
          {busy === "dismiss" ? <Loader2 size={12} className="animate-spin" /> : <X size={12} />}
          Dismiss
        </button>
        <span className="font-body text-[11px] text-ink-muted">Hides this; Anril keeps following your Services page.</span>
        {dismissReason &&<span className="font-body text-[11px] text-ink-muted">{dismissReason}</span>}
      </div>

      {error && <p className="break-words font-body text-xs text-red-600">{error}</p>}
    </div>
  );
}
