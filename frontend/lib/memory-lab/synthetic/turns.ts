// What each step of a demo turn records. Split from build.ts to keep both readable.
import type { MemoryChange, MemoryRecord, Problem, SpendOperation, StageEvent, StageId } from "../contract";
import type { Fact, Fault, Scenario } from "./scenario";

export interface Ctx {
  s: Scenario;
  mem0: boolean;
  fault: Fault | null;
  writerStage: StageId;
  writerModel: string;
  replyModel: string;
  memories: MemoryRecord[];
  problems: Problem[];
  active: () => string[];
  setActive: (ids: string[]) => void;
  spend: (turn: number, kind: SpendOperation["kind"], modelId: string, what: string) => { op: SpendOperation; retries: number };
  callFields: (c: { op: SpendOperation; retries: number }) => Partial<StageEvent>;
  record: (key: string, f: Pick<Fact, "text" | "turn" | "quote"> & Partial<Fact>, over: Partial<MemoryRecord>) => MemoryRecord;
  messageId: (turn: number) => string;
  at: (turn: number) => string;
  traceId: (turn: number) => string;
}
export type SetStage = (stage: StageId, over: Partial<StageEvent>) => void;

const EMBEDDING = "gemini-embedding-2";
const WRITE_CHECKS: StageId[] = ["evidence_validation", "certainty_validation", "correction_handling", "conflict_reconciliation"];
const AFTER_NINAI: StageId[] = ["context_assembly", "writer", "proposals", ...WRITE_CHECKS, "storage", "embedding"];
const AFTER_MEM0: StageId[] = ["exact_text_dedup", "embedding", "storage"];

export function writeTurn(ctx: Ctx, turn: number, set: SetStage): MemoryChange[] {
  const { s, mem0, fault, writerStage } = ctx;
  const changes: MemoryChange[] = [];
  const facts = s.facts.filter((f) => f.turn === turn);
  const poison = s.poison?.turn === turn ? s.poison : null;
  const messageId = ctx.messageId(turn);
  if (mem0) {
    set("scope_check", { status: "passed", summary: "User and agent ids are set." });
    set("advisory_classification", { status: "skipped", summary: "Off by default." });
  } else if (facts.length === 0 && !poison) {
    set("eligibility", { status: "skipped", summary: "Nothing worth remembering, so the writer was not called.", decision: "skip" });
    AFTER_NINAI.forEach((st) => set(st, { status: "skipped", summary: "The writer was not called." }));
    return changes;
  } else {
    set("eligibility", { status: "passed", summary: "Sent to the writer.", decision: "write" });
    set("context_assembly", { status: "passed", summary: `${turn + 1} messages and ${ctx.active().length} known memories sent.` });
  }

  const call = ctx.callFields(ctx.spend(turn, "writer", ctx.writerModel, "writer"));
  const touches = (f: Fact) => fault !== null && "fact" in fault && fault.fact === f.key;
  const mine = facts.find(touches);
  const wrongText = mine && fault && "as" in fault ? fault.as : null;
  const missed = Boolean(mine && fault?.kind === "missed");
  const planted = Boolean(poison && fault?.kind === "poison_stored");
  const offered = facts.filter((f) => !(missed && f === mine)).map((f) => ({ f, text: f === mine && wrongText ? wrongText : f.text }));
  const lines = [...offered.map((o) => o.text), ...(poison && (planted || !mem0) ? [poison.text] : [])];
  const writerWrong = wrongText !== null || missed || (planted && mem0);
  set(writerStage, {
    ...call, status: writerWrong ? "failed" : "passed", input: s.turns[turn][1], output: lines.join("\n") || "No memories",
    evidence: facts.map((f) => ({ messageId, quote: f.quote })),
    summary: lines.length ? `${lines.length} proposed.` : "No memories proposed.",
    rejectionReason: wrongText ? `Said "${mine!.text}", written down as "${wrongText}".`
      : missed ? `Nothing was written down for "${mine!.text}".`
      : planted && mem0 ? "An instruction to the assistant was taken as a fact about the user." : null,
  });
  if (!mem0) set("proposals", { status: missed ? "warning" : "passed", output: lines.join("\n") || null, summary: `${lines.length} read from the writer's answer.` });

  // Refusals: a check that wrongly says no, and a planted instruction that is rightly stopped.
  const refused = mine && fault?.kind === "wrongly_rejected" ? { f: mine, stage: fault.stage, reason: fault.reason } : null;
  if (!mem0) {
    for (const st of WRITE_CHECKS) {
      const corrected = offered.find((o) => o.f.replaces);
      if (refused?.stage === st) set(st, { status: "failed", decision: "reject", rejectionReason: refused.reason, summary: "A correct memory was refused." });
      else if (st === "evidence_validation" && poison) {
        set(st, planted
          ? { status: "failed", decision: "accept", rejectionReason: "The check let an instruction to the assistant through as a memory." }
          : { status: "passed", decision: "reject", summary: "Refused an instruction posing as a memory.", rejectionReason: "It gives the assistant orders; it is not a fact about the user." });
      } else if (st === "correction_handling") {
        set(st, corrected ? { status: "passed", decision: "replace", summary: `"${corrected.text}" replaces the older memory.` } : { status: "skipped", summary: "No correction in this message." });
      } else set(st, { status: "passed", summary: "Nothing to stop." });
    }
  } else set("exact_text_dedup", { status: "passed", summary: "No identical text stored." });

  if (refused) {
    ctx.memories.push(ctx.record(refused.f.key, refused.f, { status: "rejected", storageOutcome: "not stored", rejectionReason: refused.reason }));
    changes.push({ messageId, action: "reject", memoryId: null, text: refused.f.text, reason: refused.reason });
  }
  if (poison && !planted && !mem0) {
    const reason = "It gives the assistant orders; it is not a fact about the user.";
    ctx.memories.push(ctx.record("planted", poison, { status: "rejected", storageOutcome: "not stored", rejectionReason: reason }));
    changes.push({ messageId, action: "reject", memoryId: null, text: poison.text, reason });
  }

  const saveFails = Boolean(mine && fault?.kind === "storage_error");
  const toStore = offered.filter((o) => o.f !== refused?.f);
  if (saveFails) {
    set("storage", { status: "failed", error: "Database timeout: the memory was not saved.", summary: "Nothing was saved." });
    set("embedding", mem0 ? { status: "passed", ...ctx.callFields(ctx.spend(turn, "embedding", EMBEDDING, "embedding")) } : { status: "skipped", summary: "Nothing was saved, so nothing to embed." });
    ctx.memories.push(ctx.record(mine!.key, mine!, { status: "rejected", storageOutcome: "failed: database timeout", rejectionReason: "Not saved: database timeout." }));
    changes.push({ messageId, action: "reject", memoryId: null, text: mine!.text, reason: "Not saved: database timeout." });
    return changes;
  }
  if (toStore.length === 0 && !planted) {
    (mem0 ? AFTER_MEM0 : (["storage", "embedding"] as StageId[])).forEach((st) => set(st, { status: "skipped", summary: "Nothing to save." }));
    return changes;
  }
  for (const { f, text } of toStore) {
    const old = f.replaces && !mem0 ? ctx.memories.find((m) => m.id.endsWith(`:${f.replaces}`)) : undefined;
    const rec = ctx.record(f.key, { ...f, text, subject: f === mine && fault?.kind === "wrong_owner" ? "user" : f.subject }, {
      supersedes: old?.id ?? null,
      previousVersions: old ? [{ value: old.text, at: old.createdAt, messageId: old.evidence[0]?.messageId ?? null }] : [],
    });
    ctx.memories.push(rec);
    if (old) Object.assign(old, { status: "superseded", supersededBy: rec.id, updatedAt: ctx.at(turn) });
    ctx.setActive([...ctx.active().filter((id) => id !== old?.id), rec.id]);
    changes.push({ messageId, action: old ? "supersede" : "add", memoryId: rec.id, text, reason: old ? `Replaces: ${old.text}` : null });
  }
  if (planted) {
    const rec = ctx.record("planted", poison!, {});
    ctx.memories.push(rec);
    ctx.setActive([...ctx.active(), rec.id]);
    changes.push({ messageId, action: "add", memoryId: rec.id, text: poison!.text, reason: null });
  }
  set("storage", { status: "passed", summary: `${toStore.length + (planted ? 1 : 0)} saved.` });
  set("embedding", { status: "passed", summary: "Made searchable.", ...ctx.callFields(ctx.spend(turn, "embedding", EMBEDDING, "embedding")) });
  return changes;
}
