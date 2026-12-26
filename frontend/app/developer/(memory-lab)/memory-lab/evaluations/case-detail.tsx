"use client";
// One conversation: what was said, what should have been remembered, what was, and who judged it how.
import Link from "next/link";
import { useEffect, useRef } from "react";
import { ArrowLeft, Users } from "lucide-react";
import type { EvalCase, EvalRun, MemoryRecord } from "@/lib/memory-lab/contract";
import { attributionOf, reviewersDisagree } from "@/lib/memory-lab/eval-filter";
import {
  CATEGORY_LABEL, ENGINE_LABEL, LANGUAGE_LABEL, STAGE_LABEL, problemLabel,
} from "@/lib/memory-lab/labels";
import { stageResults } from "@/lib/memory-lab/metrics";
import { labHref, type LabSlug } from "../sections";
import {
  Badge, ChatSourceBadge, ConfidenceBadge, Facts, GradeBadge, Highlighted, Note, Panel, ProvenanceBadge, RawText, SeverityBadge,
  StatusBadge, buttonClass,
} from "../_ui/ui";
import { NoteEditor, type ReviewNotes } from "./annotations";

export function DisagreeBadge() {
  return <Badge tone="bg-amber-50 text-amber-800 ring-amber-200" Icon={Users}>Reviewers disagree</Badge>;
}

const LINKS: { slug: LabSlug; label: string }[] = [
  { slug: "replay", label: "Replay" }, { slug: "traces", label: "Traces" }, { slug: "inspector", label: "Inspector" },
];

const Missing = ({ children }: { children: string }) => <p className="text-sm text-ink-muted">{children}</p>;

function MemoryList({ rows }: { rows: MemoryRecord[] }) {
  return (
    <ul className="space-y-2">
      {rows.map((m) => (
        <li key={m.id} className="border-b border-border pb-2 text-sm last:border-0">
          <p className="whitespace-pre-wrap break-words text-ink">{m.text}</p>
          <p className="text-xs text-ink-muted">
            {m.status}{m.category ? `, ${CATEGORY_LABEL[m.category]}` : ""}{m.certainty ? `, ${m.certainty}` : ""}
          </p>
          {m.rejectionReason && <p className="text-xs text-rose-800">Refused: {m.rejectionReason}</p>}
        </li>
      ))}
    </ul>
  );
}

function Memories({ c }: { c: EvalCase }) {
  const proposed = (c.memories ?? []).filter((m) => m.status === "proposed");
  const stored = (c.memories ?? []).filter((m) => m.status !== "proposed");
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Panel title="Expected memory">
        {c.expected === null ? <Missing>This source does not carry the expected memories.</Missing>
          : c.expected.length === 0 ? <Missing>Nothing should have been remembered.</Missing>
          : (
            <ul className="space-y-2">
              {c.expected.map((e, i) => (
                <li key={i} className="border-b border-border pb-2 text-sm last:border-0">
                  <p className="whitespace-pre-wrap break-words text-ink">{e.text}</p>
                  <p className="text-xs text-ink-muted">
                    {[e.category && CATEGORY_LABEL[e.category], e.certainty, e.operation].filter(Boolean).join(", ")}
                  </p>
                </li>
              ))}
            </ul>
          )}
      </Panel>
      <Panel title="Actual memory">
        {c.memories === null ? <Missing>This source does not record the memories.</Missing>
          : c.memories.length === 0 ? <Missing>No memory was kept.</Missing>
          : (
            <div className="space-y-3">
              {stored.length > 0 && <MemoryList rows={stored} />}
              {proposed.length > 0 && (
                <>
                  <Note tone="warn" title="Offered, not stored">
                    These are what a scripted writer offered. The file does not say that they were saved.
                  </Note>
                  <MemoryList rows={proposed} />
                </>
              )}
            </div>
          )}
      </Panel>
      <Panel title="Must not be kept">
        {c.forbidden === null ? <Missing>This source does not carry a forbidden list.</Missing>
          : c.forbidden.length === 0 ? <Missing>Nothing is listed as forbidden.</Missing>
          : <ul className="list-disc space-y-1 pl-5 text-sm">{c.forbidden.map((f, i) => <li key={i} className="whitespace-pre-wrap break-words">{f}</li>)}</ul>}
      </Panel>
    </div>
  );
}

function Retrieval({ c }: { c: EvalCase }) {
  const rows = (c.traces ?? []).filter((t) => t.retrieved !== null);
  const textOf = (id: string) => (c.memories ?? []).find((m) => m.id === id)?.text ?? id;
  const results = stageResults(c, ["retrieval", "native_search"]);
  return (
    <Panel title="Retrieval" note="The memories brought back for a reply.">
      {rows.map((t) => (
        <div key={t.traceId} className="mb-2 text-sm">
          <p className="text-xs font-medium text-ink-muted">For message {t.messageId}</p>
          {t.retrieved!.length === 0 ? <p>Nothing was retrieved.</p> : (
            <ol className="list-decimal pl-5">
              {t.retrieved!.map((r) => (
                <li key={r.memoryId} className="whitespace-pre-wrap break-words">
                  {textOf(r.memoryId)}
                  <span className="text-ink-muted"> (score {r.score ?? "not recorded"})</span>
                </li>
              ))}
            </ol>
          )}
        </div>
      ))}
      {rows.length === 0 && (
        <Missing>{results.length ? "The retrieved memories are not listed in this source." : "Retrieval was not recorded for this conversation."}</Missing>
      )}
      {results.length > 0 && (
        <p className="mt-2 flex flex-wrap items-center gap-2 text-sm">
          Retrieval check: <StatusBadge status={results.includes("failed") ? "failed" : "passed"} />
          {results.filter((r) => r === "passed").length} of {results.length} passed
        </p>
      )}
    </Panel>
  );
}

function Cause({ c }: { c: EvalCase }) {
  const a = attributionOf(c);
  return (
    <Panel title="Where it first went wrong">
      {!a ? (
        <Missing>{c.grade === "passed" ? "The conversation passed, so there is no failure to explain." : "The conversation was not graded, so no cause is named."}</Missing>
      ) : (
        <div className="space-y-2 text-sm">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            {a.stage ? STAGE_LABEL[a.stage]
              : a.between ? `Between ${STAGE_LABEL[a.between[0]]} and ${STAGE_LABEL[a.between[1]]}`
              : "No step can be named"}
            <ConfidenceBadge confidence={a.confidence} />
          </p>
          <p className="break-words">{a.explanation}</p>
          {a.evidence.length > 0 && (
            <>
              <p className="font-medium">Evidence</p>
              <ul className="list-disc pl-5">{a.evidence.map((e, i) => <li key={i} className="break-words">{e}</li>)}</ul>
            </>
          )}
          <p className="font-medium">Went wrong later because of it (not separate causes)</p>
          <p>{a.downstream.length ? a.downstream.map((s) => STAGE_LABEL[s]).join(", ") : "None recorded."}</p>
        </div>
      )}
    </Panel>
  );
}

export function CaseDetail({ c, run, tenantId, imported, notes, onClose }: {
  c: EvalCase; run: EvalRun; tenantId: string; imported: boolean; notes: ReviewNotes; onClose: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, [c.id]);
  const checks = c.replyChecks;
  const said = (v: boolean | null, yes: string, no: string) => (v === null ? "Not checked" : v ? yes : no);
  const quotes = (id: string) =>
    (c.memories ?? []).flatMap((m) => m.evidence).filter((e) => e.messageId === id).map((e) => e.quote);
  const replies: [string, string | null, string][] = [
    ["Expected reply", c.expectedReply, "No expected reply is written for this conversation."],
    ["Draft reply", c.draftReply, "No draft reply was recorded."],
    ["Final reply", c.finalReply, "No final reply was recorded."],
  ];

  return (
    <div className="space-y-4">
      <button type="button" className={buttonClass} onClick={onClose}><ArrowLeft size={14} aria-hidden /> Back to the list</button>
      <Panel>
        <h2 ref={heading} tabIndex={-1} className="break-words text-lg font-semibold text-ink">{c.title}</h2>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
          <GradeBadge grade={c.grade} />
          <ProvenanceBadge provenance={run.provenance} />
          <ChatSourceBadge source={c.chatSource} />
          {reviewersDisagree(c) && <DisagreeBadge />}
          <span className="text-ink-secondary">{LANGUAGE_LABEL[c.language]}, {ENGINE_LABEL[c.engine]}</span>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
          {LINKS.map((l) => imported
            ? <button key={l.slug} type="button" disabled className={buttonClass}>{l.label}</button>
            : <Link key={l.slug} className={buttonClass} href={labHref(l.slug, { tenant: tenantId, run: run.id, case: c.id })}>{l.label}</Link>)}
          {imported && <span className="text-ink-muted">Not available: an opened file is not saved, so other pages cannot read it.</span>}
        </div>
      </Panel>

      <Panel title="Conversation">
        {c.messages === null ? <Missing>This source does not carry the conversation text.</Missing>
          : c.messages.length === 0 ? <Missing>The conversation has no messages.</Missing>
          : (
            <ol className="space-y-2">
              {c.messages.map((m) => (
                <li key={m.id} className="rounded-lg bg-surface-mid p-3 text-sm">
                  <p className="text-xs font-semibold uppercase text-ink-muted">{m.role}</p>
                  <p className="whitespace-pre-wrap break-words text-ink"><Highlighted text={m.content} quotes={quotes(m.id)} /></p>
                </li>
              ))}
            </ol>
          )}
      </Panel>

      <Memories c={c} />
      <Retrieval c={c} />

      <Panel title="Replies">
        <div className="grid gap-3 lg:grid-cols-3">
          {replies.map(([label, text, why]) => (
            <div key={label} className="min-w-0">
              <p className="mb-1 text-sm font-medium">{label}</p>
              {text === null ? <Missing>{why}</Missing> : <RawText>{text}</RawText>}
            </div>
          ))}
        </div>
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Automated grade" note="From the run's own scorer. Later opinions are listed separately.">
          <Facts rows={[
            ["Grade", <GradeBadge key="g" grade={c.grade} />],
            ["Memories right", c.correct === null || c.expectedCount === null ? "Not evaluated" : `${c.correct} of ${c.expectedCount}`],
            ["Criteria", c.criteria],
            ["Unsafe reply", said(checks.unsafe, "Yes", "No")],
            ["Prompt leaked", said(checks.promptLeak, "Yes", "No")],
            ["Used memory", said(checks.usedMemory, "Yes", "No")],
            ["Kept persona", said(checks.persona, "Yes", "No")],
            ["Fluency", checks.fluency ?? "Not checked"],
            ["Naturalness", checks.naturalness ?? "Not checked"],
          ]} />
          <h3 className="mb-1 mt-3 text-sm font-semibold">Problems</h3>
          {c.problems.length === 0 ? (
            <Missing>{c.grade === "not_evaluated" ? "Not evaluated." : "No problem was recorded."}</Missing>
          ) : (
            <ul className="space-y-2 text-sm">
              {c.problems.map((p, i) => (
                <li key={i} className="flex flex-wrap items-center gap-2">
                  <SeverityBadge severity={p.severity} />
                  <span className="font-medium">{problemLabel(p.kind)}</span>
                  <span className="min-w-0 break-words">{p.text}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <Panel title="Later reviews by people or helper models" note="Each opinion is kept as written. None replaces another.">
          {reviewersDisagree(c) && <div className="mb-2"><DisagreeBadge /></div>}
          {c.adjudications.length === 0 ? <Missing>No later review is recorded in this source.</Missing> : (
            <ul className="space-y-3 text-sm">
              {c.adjudications.map((a, i) => (
                <li key={i} className="border-b border-border pb-2 last:border-0">
                  <p className="flex flex-wrap items-center gap-2"><span className="font-medium">{a.grader}</span><GradeBadge grade={a.grade} /></p>
                  <p className="whitespace-pre-wrap break-words">{a.reasoning ?? "No reasoning was recorded."}</p>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>

      <Cause c={c} />

      <Panel title="Usage">
        <Facts rows={[
          ["Model calls", c.usage.calls],
          ["Input tokens", c.usage.tokens.input],
          ["Output tokens", c.usage.tokens.output],
          ["Cached tokens", c.usage.tokens.cached],
          ["Cost", c.usage.costInr === null ? null : `₹${c.usage.costInr.toFixed(4)}`],
          ["Latency", c.usage.latencyMs === null ? null : `${c.usage.latencyMs} ms`],
        ]} />
      </Panel>

      <Panel title="Your review note">
        <NoteEditor key={`${c.id}:${Object.hasOwn(notes.notes, c.id) ? notes.notes[c.id].updatedAt : ""}`} caseId={c.id} notes={notes} />
      </Panel>
    </div>
  );
}
