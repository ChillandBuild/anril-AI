"use client";
import type { EvalCase, MemoryRecord, MessageTrace } from "@/lib/memory-lab/contract";
import type { finalFromScore } from "@/lib/memory-lab/replay";
import { CHANGE_LABEL, MemoryLine } from "../_ui/case";
import { Badge, Note, Panel } from "../_ui/ui";

export interface Shown { changes: boolean; rejected: boolean; retrieved: boolean; evidence: boolean }

const Heading = ({ children }: { children: React.ReactNode }) => <h3 className="mb-1.5 text-sm font-semibold text-ink">{children}</h3>;

/** snapshot = what was in force at that moment, so a memory that ended afterwards is not shown as already ended. */
function List({ items, empty, snapshot }: { items: MemoryRecord[]; empty: string; snapshot?: boolean }) {
  if (items.length === 0) return <p className="text-sm text-ink-muted">{empty}</p>;
  return <ul className="space-y-2.5">{items.map((m) => {
    const ended = m.status === "superseded" || m.status === "deleted";
    return <li key={m.id}>{snapshot
      ? <MemoryLine m={m} then={{ status: ended ? null : m.status }} extra={ended && <Badge>{m.status === "deleted" ? "Deleted later" : "Replaced later"}</Badge>} />
      : <MemoryLine m={m} />}</li>;
  })}</ul>;
}

export function MemoryPanel({ c, trace, shown, before, after, final }: {
  c: EvalCase; trace: MessageTrace | null; shown: Shown; before: MemoryRecord[] | null; after: MemoryRecord[] | null;
  final: ReturnType<typeof finalFromScore>;
}) {
  const byId = new Map((c.memories ?? []).map((m) => [m.id, m]));
  const changes = (trace?.changes ?? []).filter((x) => (x.action === "reject" ? shown.rejected : shown.changes));
  const proposed = (c.memories ?? []).filter((m) => m.status === "proposed");
  return (
    <Panel title="Memory">
      <div className="space-y-4" data-testid="memory-panel">
        {(shown.changes || shown.rejected) && (
          <div><Heading>Changed by this message</Heading>
            {trace?.changes == null ? <p className="text-sm text-ink-muted">Not recorded.</p>
              : changes.length === 0 ? <p className="text-sm text-ink-muted">Nothing changed.</p>
              : <ul className="space-y-1.5">{changes.map((x, i) => (
                  <li key={i} className="text-sm text-ink"><Badge>{CHANGE_LABEL[x.action]}</Badge> {x.text}{x.reason && <span className="text-ink-secondary"> ({x.reason})</span>}</li>
                ))}</ul>}
          </div>
        )}
        {shown.retrieved && (
          <div><Heading>Retrieved for the reply</Heading>
            {trace?.retrieved == null ? <p className="text-sm text-ink-muted">Not recorded.</p>
              : trace.retrieved.length === 0 ? <p className="text-sm text-ink-muted">Nothing was retrieved.</p>
              : <ul className="space-y-1.5">{trace.retrieved.map((r) => (
                  <li key={r.memoryId} className="text-sm text-ink">{byId.get(r.memoryId)?.text ?? `Memory ${r.memoryId}, text not recorded`}
                    <span className="text-ink-muted"> ({r.score === null ? "no score recorded" : `score ${r.score}`})</span></li>
                ))}</ul>}
          </div>
        )}
        {before && after ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <div><Heading>Before</Heading><List items={before} empty="Empty" snapshot /></div>
            <div><Heading>After</Heading><List items={after} empty="Empty" snapshot /></div>
          </div>
        ) : (
          <>
            <Note tone="warn" title="Memory at this point can't be reconstructed">No before and after snapshot was recorded for this message.</Note>
            {final && (
              <div data-testid="final-memory"><Heading>At the end of the conversation, from the score</Heading>
                <ul className="space-y-1 text-sm">
                  {final.kept.map((t) => <li key={`k${t}`}><Badge tone="bg-emerald-50 text-emerald-800 ring-emerald-200">Kept, expected</Badge> {t}</li>)}
                  {final.missed.map((t) => <li key={`m${t}`}><Badge tone="bg-rose-50 text-rose-800 ring-rose-200">Missing</Badge> {t}</li>)}
                  {final.extra.map((t) => <li key={`x${t}`}><Badge tone="bg-rose-50 text-rose-800 ring-rose-200">Kept, should not be</Badge> {t}</li>)}
                </ul>
              </div>
            )}
            {proposed.length > 0 && <div><Heading>What the writer proposed</Heading><List items={proposed} empty="" /></div>}
          </>
        )}
      </div>
    </Panel>
  );
}
