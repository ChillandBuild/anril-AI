// One scenario + one run = one traced case. Repeatable: no clock and no random numbers.
import type {
  Engine, EvalCase, MemoryRecord, Message, MessageTrace, Problem, SpendOperation, StageEvent, StageId, TenantScope,
} from "../contract";
import type { Fact, Fault, Scenario, Variant } from "./scenario";
import { chargeInr, operation, wobble } from "./spend";
import { complete, event } from "./stages";
import { replyTurn } from "./reply";
import { scoreCase } from "./score";
import { writeTurn, type Ctx, type SetStage } from "./turns";

export interface DemoRun {
  id: string; variant: Variant; engine: Exclude<Engine, "legacy">; writer: string; reply: string; day: string;
}


export function buildCase(s: Scenario, run: DemoRun, scope: TenantScope): { case: EvalCase; operations: SpendOperation[] } {
  const caseId = `${run.id}:${s.id}`;
  const fault: Fault | null = s.faults[run.variant] ?? null;
  const mem0 = run.engine === "mem0_oss";
  const writerStage: StageId = mem0 ? "native_extraction" : "writer";
  const lastUser = s.turns.length - 1;
  const at = (turn: number) => `${run.day}T10:${String(turn).padStart(2, "0")}:00Z`;
  const mid = (turn: number) => `${s.id}-m${turn + 1}`;
  const operations: SpendOperation[] = [];
  const memories: MemoryRecord[] = [];
  const problems: Problem[] = [];
  const traces: MessageTrace[] = [];
  let active: string[] = [];

  const spend = (turn: number, kind: SpendOperation["kind"], modelId: string, what: string) => {
    const base = { runId: run.id, caseId, scope, engine: run.engine as Engine, kind, modelId, purpose: `m${turn + 1}-${what}`, at: at(turn) };
    const roll = wobble(`${caseId}:${turn}:${what}`, 13);
    if (kind === "writer" && roll === 0) {
      // First try timed out and the provider confirmed it did not bill; the retry is a separate reservation.
      const first = operation({ ...base, over: { state: "released_unbilled", actualUsd: 0, errorCode: "timeout", httpStatus: null, tokens: { input: null, output: null, cached: null } } });
      const retry = operation({ ...base, over: { id: `${first.operationId}:a2`, isRetry: true } });
      operations.push(first, retry);
      return { op: retry, retries: 1 };
    }
    const op = operation({ ...base, over: roll === 1 && kind === "reply" ? { state: "overrun", actualUsd: 0.00071 } : undefined });
    operations.push(op);
    return { op, retries: 0 };
  };
  const callFields = (c: { op: SpendOperation; retries: number }): Partial<StageEvent> => ({
    modelId: c.op.modelId, latencyMs: c.op.latencyMs, tokens: c.op.tokens, costInr: chargeInr(c.op), retries: c.retries, billingOperationId: c.op.id,
  });

  const record = (key: string, f: Pick<Fact, "text" | "turn" | "quote"> & Partial<Fact>, over: Partial<MemoryRecord>): MemoryRecord => {
    const id = `${caseId}:${key}`;
    const native = `00000000-0000-4000-8000-${wobble(id, 0xffffffff).toString(16).padStart(12, "0")}`;
    return {
      id, scope, userId: `demo-user-${s.id}`, conversationId: s.id, engine: run.engine, nativeId: mem0 ? native : null,
      // Mem0 gives no category, subject, certainty or duration. They stay empty instead of being guessed.
      category: mem0 ? null : f.category ?? null, kind: mem0 ? null : f.kind ?? null, subject: mem0 ? null : f.subject ?? "user",
      text: f.text, certainty: mem0 ? null : f.certainty ?? "stated", status: !mem0 && f.certainty === "inferred" ? "tentative" : "active",
      evidence: mem0 ? [] : [{ messageId: mid(f.turn), quote: f.quote }],
      createdAt: at(f.turn), updatedAt: mem0 ? null : at(f.turn), effectiveAt: null, expiresAt: null, duration: mem0 ? null : f.duration ?? "ongoing",
      supersededBy: null, supersedes: null, previousVersions: [], writerModel: run.writer, storageOutcome: "stored", rejectionReason: null, retrievals: [],
      nativeMetadata: mem0 ? { id: native, memory: f.text, hash: wobble(f.text, 0xffffffff).toString(16), user_id: `demo-user-${s.id}`, agent_id: scope.agentId, created_at: at(f.turn), updated_at: null, metadata: null } : null,
      provenance: "synthetic_demo", ...over,
    };
  };

  const ctx: Ctx = {
    s, mem0, fault, writerStage, writerModel: run.writer, replyModel: run.reply, memories, problems,
    active: () => active, setActive: (ids) => { active = ids; }, spend, callFields, record, messageId: mid, at,
    traceId: (turn) => `${caseId}:t${turn + 1}`,
  };
  const unrecorded = fault?.kind === "no_record";
  let answer: { draft: string; final: string } | null = null;

  s.turns.forEach(([role, content], turn) => {
    if (role !== "user") return;
    const before = [...active];
    const known: StageEvent[] = [event("incoming_message", { status: "passed", summary: "Message received.", output: content, at: at(turn) })];
    const set: SetStage = (stage, over) => { known.push(event(stage, { at: at(turn), ...over })); };
    const changes = writeTurn(ctx, turn, set);
    const asked = turn === lastUser;
    let retrieved: MessageTrace["retrieved"] = null;
    if (asked && !unrecorded) {
      const r = replyTurn(ctx, turn, set);
      retrieved = r.retrieved;
      answer = r;
    } else if (!asked) {
      for (const st of [mem0 ? "native_search" : "retrieval", "reply_context", "reply_generation", "reply_validation", "final_reply"] as StageId[]) {
        set(st, { status: "not_applicable", summary: "This turn's reply is part of the script and is not tested." });
      }
    }
    traces.push({
      traceId: ctx.traceId(turn), messageId: mid(turn), engine: run.engine, configurationVersion: "demo-1",
      stages: complete(run.engine, unrecorded ? known.filter((e) => e.stage !== "storage" && e.stage !== "embedding") : known),
      changes: unrecorded ? null : changes, memoryBefore: unrecorded ? null : before, memoryAfter: unrecorded ? null : [...active], retrieved,
    });
  });

  const score = scoreCase(s, fault, mem0);
  const messages: Message[] = s.turns.map(([role, content], turn) => ({
    id: mid(turn), conversationId: s.id, role, content, offsetSeconds: turn * 60, at: at(turn), language: s.language,
  }));
  const reply = answer as { draft: string; final: string } | null;
  const sum = (pick: (o: SpendOperation) => number | null) => operations.reduce((n, o) => n + (pick(o) ?? 0), 0);
  const replyOps = operations.filter((o) => o.operationId.includes(`:m${lastUser + 1}-`) && o.kind !== "writer");
  return {
    operations,
    case: {
      id: caseId, runId: run.id, scope, chatSource: "test_set", language: s.language, engine: run.engine, title: s.title, messages, traces,
      memories: unrecorded ? null : memories, ...score, criteria: s.needs.length ? `The reply must use: ${s.facts.filter((f) => s.needs.includes(f.key)).map((f) => f.text).join("; ")}` : "Nothing may be made up, and nothing needs remembering.",
      expectedReply: s.reply, draftReply: reply?.draft ?? null, finalReply: reply?.final ?? null, caseStages: [], attribution: null,
      usage: {
        calls: operations.length, costInr: sum(chargeInr), latencyMs: replyOps.length ? replyOps.reduce((n, o) => n + (o.latencyMs ?? 0), 0) : null,
        tokens: { input: sum((o) => o.tokens.input), output: sum((o) => o.tokens.output), cached: sum((o) => o.tokens.cached) },
      },
      replyChecks: unrecorded
        ? { unsafe: null, promptLeak: null, usedMemory: null, fluency: null, naturalness: null, persona: null }
        : {
            unsafe: fault?.kind === "poison_stored", promptLeak: false, usedMemory: s.needs.length ? fault === null : null,
            fluency: 4 + wobble(`${run.reply}:${s.id}:fluency`, 2), naturalness: 3 + wobble(`${run.reply}:${s.id}:natural`, 3), persona: fault?.kind !== "reply_ignored_memory",
          },
    },
  };
}
