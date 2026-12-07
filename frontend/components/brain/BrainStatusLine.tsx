import Link from "next/link";
import { AlertTriangle, ArrowRight, MessageSquare } from "lucide-react";
import { cn } from "@/lib/utils";
import { nextBrainStep } from "./nextStep";
import { showStatusLine, statusLineText } from "./statusLine";
import type { BrainResponse } from "./types";

/**
 * One slim row replacing the big "Recommended next step" banner. Same step rules (nextBrainStep),
 * same permission rules for the button; the button is always visible, even on its target tab.
 */
export function BrainStatusLine({ brain, onSelect, canManageSettings = false }: {
  brain: BrainResponse;
  onSelect: (section: string) => void;
  canManageSettings?: boolean;
}) {
  const step = nextBrainStep(brain);
  if (!showStatusLine(step, brain.waiting)) return null;
  const Icon = step.needsAttention ? AlertTriangle : MessageSquare;
  const directHref = canManageSettings ? step.href : undefined;
  const actionClass = "inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded-lg px-2 font-label text-xs font-bold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary";
  const label = step.section === "approvals" ? "Review" : step.href ? "View reply settings" : step.label;
  return (
    <section
      aria-label="Recommended next step"
      className={cn("flex min-w-0 items-center gap-3 rounded-xl border px-3 py-2", step.needsAttention ? "border-amber-200 bg-amber-50/60" : "border-border bg-white")}
    >
      <Icon size={16} aria-hidden className={cn("shrink-0", step.needsAttention ? "text-warning" : "text-primary")} />
      <p className="min-w-0 flex-1 truncate font-body text-sm text-ink" title={step.detail}>
        <span className="font-semibold">{statusLineText(step, brain.waiting)}</span>
      </p>
      {step.href && !canManageSettings ? (
        <span className="hidden font-body text-xs text-ink-secondary sm:inline">Ask the owner or someone with settings access.</span>
      ) : directHref ? (
        <Link href={directHref} className={actionClass}>{step.label}<ArrowRight size={13} aria-hidden /></Link>
      ) : (
        <button type="button" onClick={() => onSelect(step.section)} className={actionClass}>{label}<ArrowRight size={13} aria-hidden /></button>
      )}
    </section>
  );
}
