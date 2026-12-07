"use client";

import { useState } from "react";
import Link from "next/link";
import { timeAgo } from "@/lib/utils";
import { FALLBACK_HANDOVER_LABEL, handoverReasonDetails, handoverReasonLabel } from "@/lib/handoverReason";
import { handoverAction, type HandoverAction } from "./brainLogic";
import { SectionCard } from "./SectionCard";
import { ROW_BUTTON_CLASS, ROW_LINK_CLASS } from "./WaitingRow";
import { FILTER_LABELS, FILTER_ORDER, PAGE_SIZE, filterCounts, filterHandovers, visibleItems, type HandoverFilter } from "./handoverFilter";
import type { BrainHandover } from "./types";

/** The reason's own label wins; the server's kind only fills in when the text is unrecognised. */
function labelFor(h: BrainHandover): string {
  const label = handoverReasonLabel(h.reason);
  if (label !== FALLBACK_HANDOVER_LABEL) return label;
  if (h.kind === "knowledge_gap") return "Asked something not in your info";
  if (h.kind === "asked_for_human") return "Wants a person";
  return label;
}

function addAnswerHref(question: string | null): string {
  const params = new URLSearchParams({ tab: "situations" });
  if (question?.trim()) params.set("question", question.trim());
  return `/dashboard/knowledge?${params.toString()}`;
}

function chatHref(leadId: string): string {
  return `/dashboard/conversations?lead=${encodeURIComponent(leadId)}`;
}

function HandoverActionView({ action, question }: { action: HandoverAction; question: string | null }) {
  if (action.kind === "none") return null;
  if (action.kind === "no_inbox_access") {
    return <p className="mt-2 font-body text-xs text-ink-muted">Chat details need inbox access</p>;
  }
  return (
    <div className="mt-2">
      {action.kind === "add_answer" ? (
        <Link href={addAnswerHref(question)} className={ROW_BUTTON_CLASS}>
          Add an answer
        </Link>
      ) : (
        <Link href={chatHref(action.leadId)} className={ROW_LINK_CLASS}>
          Open the chat
        </Link>
      )}
    </div>
  );
}

function HandoverRow({ handover, readOnly, canManageKnowledge }: { handover: BrainHandover; readOnly: boolean; canManageKnowledge: boolean }) {
  const action = handoverAction(handover, readOnly);
  const permittedAction = action.kind === "add_answer" && !canManageKnowledge ? { kind: "none" as const } : action;
  return (
    <li className="min-w-0 rounded-xl border border-border-subtle bg-surface-low px-3 py-2.5">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="rounded-full bg-primary-50 px-2 py-0.5 font-label text-[10px] font-bold text-primary">
          {labelFor(handover)}
        </span>
        <span className="font-body text-[11px] text-ink-muted">{timeAgo(handover.opened_at)}</span>
      </div>
      {handoverReasonDetails(handover.reason) && (
        <details className="mt-1 font-body text-xs text-ink-secondary">
          <summary className="cursor-pointer text-ink-muted">Details</summary>
          <p className="mt-1 break-words">{handover.reason}</p>
        </details>
      )}
      <p className="mt-1 break-words font-body text-xs text-ink-secondary">
        <span className="font-bold">Likely message: </span>
        {handover.likely_question ? (
          <span>&ldquo;{handover.likely_question}&rdquo;</span>
        ) : (
          <span className="text-ink-muted">not available for this one</span>
        )}
      </p>
      <HandoverActionView action={permittedAction} question={handover.likely_question} />
    </li>
  );
}

function HandoverList({
  handovers,
  readOnly,
  canManageKnowledge,
}: {
  handovers: BrainHandover[];
  readOnly: boolean;
  canManageKnowledge: boolean;
}) {
  return (
    <ul className="flex flex-col gap-2">
      {handovers.map((handover) => (
        <HandoverRow
          key={handover.handover_id}
          handover={handover}
          readOnly={readOnly}
          canManageKnowledge={canManageKnowledge}
        />
      ))}
    </ul>
  );
}

const EMPTY_TEXT = "No customers have needed a human recently.";

function FilteredHandovers({ handovers, readOnly, canManageKnowledge }: { handovers: BrainHandover[]; readOnly: boolean; canManageKnowledge: boolean }) {
  const [filter, setFilter] = useState<HandoverFilter>("all");
  const [shown, setShown] = useState(PAGE_SIZE);
  const counts = filterCounts(handovers);
  const { rows, remaining } = visibleItems(filterHandovers(handovers, filter), shown);

  function pick(next: HandoverFilter) {
    setFilter(next);
    setShown(PAGE_SIZE);
  }

  if (handovers.length === 0) {
    return <p className="font-body text-sm text-ink-secondary">{EMPTY_TEXT}</p>;
  }
  return (
    <section className="min-w-0">
      <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="Filter handovers">
        {FILTER_ORDER.map((f) => (
          <button
            key={f}
            type="button"
            aria-pressed={filter === f}
            onClick={() => pick(f)}
            className={`rounded-full border px-3 py-1 font-label text-xs font-bold ${
              filter === f ? "border-primary bg-primary-50 text-primary" : "border-border bg-white text-ink-secondary"
            }`}
          >
            {FILTER_LABELS[f]} ({counts[f]})
          </button>
        ))}
      </div>
      {rows.length === 0 ? (
        <p className="font-body text-sm text-ink-secondary">Nothing in this group.</p>
      ) : (
        <HandoverList handovers={rows} readOnly={readOnly} canManageKnowledge={canManageKnowledge} />
      )}
      {remaining > 0 && (
        <button
          type="button"
          onClick={() => setShown((n) => n + PAGE_SIZE)}
          className="mt-3 rounded-full border border-border bg-white px-4 py-1.5 font-label text-xs font-bold text-primary"
        >
          Load more ({remaining} left)
        </button>
      )}
    </section>
  );
}

/**
 * readOnly (operator console): the client-dashboard action links are left out.
 * showFilters (new Brain page): chips + load-more, no card title (the tab is the title).
 */
export function HandoverFeed({
  handovers,
  readOnly = false,
  canManageKnowledge = false,
  showFilters = false,
}: {
  handovers: BrainHandover[];
  readOnly?: boolean;
  canManageKnowledge?: boolean;
  showFilters?: boolean;
}) {
  if (showFilters) {
    return <FilteredHandovers handovers={handovers} readOnly={readOnly} canManageKnowledge={canManageKnowledge} />;
  }
  return (
    <SectionCard title="Why customers reached a human" subtitle="Recent chats Anril passed to your team.">
      {handovers.length === 0 ? (
        <p className="font-body text-sm text-ink-secondary">{EMPTY_TEXT}</p>
      ) : (
        <HandoverList handovers={handovers} readOnly={readOnly} canManageKnowledge={canManageKnowledge} />
      )}
    </SectionCard>
  );
}
