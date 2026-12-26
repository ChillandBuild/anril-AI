import type { EvalCase, MemoryRecord } from "./contract";

export interface MemoryFilter { text?: string; case?: string; status?: string; category?: string; user?: string; agent?: string }

/** Only the comparison is normalised, so Tamil typed on another keyboard still matches. The records are never changed. */
const fold = (s: string) => s.normalize("NFC").toLowerCase();

export function searchMemories(rows: { m: MemoryRecord; c: EvalCase }[], f: MemoryFilter) {
  const needle = fold((f.text ?? "").trim());
  return rows.filter(({ m, c }) =>
    (!f.case || c.id === f.case) && (!f.status || m.status === f.status) && (!f.user || m.userId === f.user)
    && (!f.agent || m.scope.agentId === f.agent)
    && (!f.category || (f.category === "none" ? m.category === null : m.category === f.category))
    && (!needle || [m.text, m.subject, m.id, m.nativeId, ...m.evidence.map((e) => e.quote)].some((t) => t && fold(t).includes(needle))));
}

/** Oldest to newest, following only the recorded "replaces" and "replaced by" links. Loops in bad data end the walk. */
export function chainOf(memories: MemoryRecord[], m: MemoryRecord): MemoryRecord[] {
  const byId = new Map(memories.map((x) => [x.id, x]));
  const seen = new Set([m.id]);
  const walk = (next: (x: MemoryRecord) => MemoryRecord | undefined) => {
    const out: MemoryRecord[] = [];
    for (let x = next(m); x && !seen.has(x.id); x = next(x)) { seen.add(x.id); out.push(x); }
    return out;
  };
  const older = walk((x) => (x.supersedes ? byId.get(x.supersedes) : undefined) ?? memories.find((y) => y.supersededBy === x.id));
  const newer = walk((x) => (x.supersededBy ? byId.get(x.supersededBy) : undefined) ?? memories.find((y) => y.supersedes === x.id));
  return [...older.reverse(), m, ...newer];
}
