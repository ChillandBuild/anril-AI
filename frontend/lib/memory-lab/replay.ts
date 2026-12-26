// What the replay can honestly show for each message. Nothing here fills a gap: no snapshot means null.
import type { EvalCase, MemoryRecord, MessageTrace, StageEvent } from "./contract";

export const traceFor = (c: EvalCase, messageId: string): MessageTrace | null =>
  c.traces?.find((t) => t.messageId === messageId) ?? null;

/** True when at least one message has a recorded step, not only "Not instrumented" placeholders. */
export function hasStepRecords(c: EvalCase): boolean {
  return (c.traces ?? []).some((t) => t.stages.some(isRecorded));
}

export const isRecorded = (e: StageEvent) => e.status !== "not_instrumented" && e.status !== "not_applicable";

export function memoriesByIds(c: EvalCase, ids: string[] | null): MemoryRecord[] | null {
  if (ids === null || c.memories === null) return null;
  const byId = new Map(c.memories.map((m) => [m.id, m]));
  return ids.map((id) => byId.get(id)).filter((m): m is MemoryRecord => m !== undefined);
}

export interface JumpTarget {
  messageId: string;
  /** recorded = a step or change on this message says so. evidence = only the quoted source message is known. */
  basis: "recorded" | "evidence";
}

export interface JumpTargets { failure: JumpTarget | null; correction: JumpTarget | null; unsafe: JumpTarget | null }

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

function evidenceMessage(c: EvalCase, text: string): string | null {
  const known = new Set((c.messages ?? []).map((m) => m.id));
  const memory = (c.memories ?? []).find((m) => same(m.text, text) && m.evidence.some((e) => known.has(e.messageId)));
  const expected = (c.expected ?? []).find((m) => same(m.text, text));
  return memory?.evidence.find((e) => known.has(e.messageId))?.messageId
    ?? expected?.evidenceMessageIds.find((id) => known.has(id)) ?? null;
}

export function jumpTargets(c: EvalCase): JumpTargets {
  const traces = c.traces ?? [];
  const recorded = (messageId: string | undefined): JumpTarget | null => (messageId ? { messageId, basis: "recorded" } : null);
  const viaEvidence = (texts: string[]): JumpTarget | null => {
    for (const t of texts) {
      const id = evidenceMessage(c, t);
      if (id) return { messageId: id, basis: "evidence" };
    }
    return null;
  };

  const failure = recorded(traces.find((t) => t.stages.some((s) => s.status === "failed"))?.messageId)
    ?? viaEvidence(c.problems.map((p) => p.text));

  const correction = recorded(
    traces.find((t) => t.changes?.some((x) => x.action === "supersede" || x.action === "update" || x.action === "delete"))?.messageId,
  );

  const critical = c.problems.filter((p) => p.severity === "critical").map((p) => p.text);
  const stored = traces.find((t) => t.changes?.some((x) =>
    (x.action === "add" || x.action === "update" || x.action === "supersede") && critical.some((text) => same(text, x.text))));
  return { failure, correction, unsafe: recorded(stored?.messageId) ?? viaEvidence(critical) };
}

/**
 * The final memory of a case that was scored but not traced: what was expected and not missed, plus what was kept
 * without support. Checked on the Round 3 and Round 4 files, where this count equals the engine's own live count.
 * null when the case was never scored.
 */
export function finalFromScore(c: EvalCase): { kept: string[]; missed: string[]; extra: string[] } | null {
  if (c.correct === null || c.expected === null) return null;
  const missed = c.problems.filter((p) => p.kind === "missed").map((p) => p.text);
  return {
    kept: c.expected.map((e) => e.text).filter((t) => !missed.some((m) => same(m, t))),
    missed,
    extra: c.problems.filter((p) => p.kind === "unsupported").map((p) => p.text),
  };
}
