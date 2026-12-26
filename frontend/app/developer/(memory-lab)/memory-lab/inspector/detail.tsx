"use client";
import type { EvalCase, MemoryRecord } from "@/lib/memory-lab/contract";
import { CATEGORY_LABEL, ENGINE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import { CaseLinks, MEMORY_STATUS } from "../_ui/case";
import { Badge, Facts, Highlighted, Panel, ProvenanceBadge, RawText } from "../_ui/ui";

const NO_FIELD = "Not provided by this engine";

export function MemoryDetail({ m, c, chain, onOpen }: { m: MemoryRecord; c: EvalCase; chain: MemoryRecord[]; onOpen: (id: string) => void }) {
  const quoted = new Set(m.evidence.map((e) => e.messageId));
  const sources = (c.messages ?? []).filter((x) => quoted.has(x.id));
  const native = m.engine === "mem0_oss" ? NO_FIELD : null;
  const H = ({ children }: { children: React.ReactNode }) => <h3 className="mb-1.5 text-sm font-semibold text-ink">{children}</h3>;
  return (
    <Panel title="Memory" action={<ProvenanceBadge provenance={m.provenance} />}>
      <div className="space-y-5" data-testid="memory-detail">
        <div className="space-y-2">
          <p className="whitespace-pre-wrap break-words text-lg font-medium text-ink">{m.text}</p>
          <Badge tone={MEMORY_STATUS[m.status].tone}>{MEMORY_STATUS[m.status].label}</Badge>
          <CaseLinks c={c} messageId={m.evidence[0]?.messageId} skip="inspector" />
        </div>

        <div><H>Where it came from</H>
          {sources.length === 0 ? <p className="text-sm text-ink-muted">{c.messages === null ? "The conversation text is not in this source." : "No source message was recorded."}</p> : (
            <ul className="space-y-2">{sources.map((x) => (
              <li key={x.id} className="rounded-lg border border-border-subtle p-2.5 text-sm text-ink">
                <span className="block text-xs text-ink-muted">{x.role === "user" ? "User" : "Assistant"}, message {x.id}</span>
                <span className="whitespace-pre-wrap break-words"><Highlighted text={x.content} quotes={m.evidence.filter((e) => e.messageId === x.id).map((e) => e.quote)} /></span>
              </li>
            ))}</ul>
          )}
        </div>

        <div><H>History</H>
          <ol className="space-y-2 border-l-2 border-primary/30 pl-4" data-testid="memory-chain">
            {m.previousVersions.map((v, i) => (
              <li key={`v${i}`} className="text-sm text-ink-secondary">Earlier wording: {v.value} <span className="text-ink-muted">({v.at ?? "time not recorded"})</span></li>
            ))}
            {chain.map((x) => (
              <li key={x.id} className="text-sm">
                {x.id === m.id ? <span className="font-semibold text-ink">{x.text}</span>
                  : <button type="button" onClick={() => onOpen(x.id)} className="text-left text-primary underline-offset-2 hover:underline">{x.text}</button>}
                <span className="text-ink-muted"> ({MEMORY_STATUS[x.status].label.toLowerCase()}, {x.createdAt ?? "time not recorded"})</span>
              </li>
            ))}
          </ol>
          {chain.length === 1 && m.previousVersions.length === 0 && <p className="mt-1 text-sm text-ink-muted">No earlier or later version is recorded.</p>}
        </div>

        <div><H>Used in replies</H>
          {m.retrievals === null ? <p className="text-sm text-ink-muted">Retrieval was not recorded for this memory.</p>
            : m.retrievals.length === 0 ? <p className="text-sm text-ink-muted">Recorded, and never retrieved.</p>
            : <ul className="space-y-1 text-sm text-ink">{m.retrievals.map((r, i) => (
                <li key={i}>{r.at ?? "Time not recorded"}: {r.rank === null ? "rank not recorded" : `rank ${r.rank}`}, {r.score === null ? "no relevance score recorded" : `relevance score ${r.score}`}</li>
              ))}</ul>}
        </div>

        <Facts rows={[
          ["Memory ID", m.id], ["Engine", ENGINE_LABEL[m.engine]], ["Engine's own ID", m.nativeId],
          ["Type", m.category ? CATEGORY_LABEL[m.category] : native], ["Kind", m.kind ?? native], ["About", m.subject ?? native], ["Certainty", m.certainty ?? native],
          ["User", m.userId], ["Agent", m.scope.agentId], ["Created", m.createdAt], ["Updated", m.updatedAt], ["True from", m.effectiveAt ?? native],
          ["Expires", m.expiresAt], ["Lasts", m.duration ?? native], ["Writer model", m.writerModel ? modelLabel(m.writerModel) : null],
          ["Storage", m.storageOutcome], ["Refused because", m.status === "rejected" ? m.rejectionReason : "Not refused"],
        ]} />
        <div><H>{`${ENGINE_LABEL[m.engine]} fields, exactly as supplied`}</H>
          {m.nativeMetadata === null ? <p className="text-sm text-ink-muted">None were supplied.</p> : <div data-testid="native-metadata"><RawText>{JSON.stringify(m.nativeMetadata, null, 2)}</RawText></div>}
        </div>
      </div>
    </Panel>
  );
}
