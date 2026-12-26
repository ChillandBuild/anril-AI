// The sealed challenge file: conversations, expected memories and the scripted writer's proposals.
import type { ExpectedMemory, MemoryCategory, MemoryRecord, Message, TenantScope } from "../contract";
import { arr, fail, MAX_CASES, obj, optStr, num, str, strList, type Obj } from "./guard";

export const categoryOf = (v: unknown): MemoryCategory | null =>
  v === "semantic" || v === "episodic" || v === "procedural" ? v : null;

export function challengeById(value: unknown): Map<string, Obj> {
  const list = arr(obj(value, "challenge").cases, "challenge.cases");
  if (list.length > MAX_CASES) fail("challenge.cases", `more than ${MAX_CASES} cases`);
  return new Map(list.map((c, i) => {
    const o = obj(c, `challenge.cases[${i}]`);
    return [str(o.id, `challenge.cases[${i}].id`), o];
  }));
}

export function readMessages(c: Obj, p: string): Message[] {
  return arr(c.messages, `${p}.messages`).map((raw, i) => {
    const q = `${p}.messages[${i}]`;
    const m = obj(raw, q);
    const role = str(m.role, `${q}.role`);
    if (role !== "user" && role !== "assistant" && role !== "system") fail(`${q}.role`, "unknown role");
    return {
      id: str(m.id, `${q}.id`), conversationId: str(m.conversation, `${q}.conversation`), role: role as Message["role"],
      content: str(m.content, `${q}.content`),
      offsetSeconds: m.after_seconds === undefined ? null : num(m.after_seconds, `${q}.after_seconds`),
      at: null, language: null,
    };
  });
}

export function readExpected(c: Obj, p: string): ExpectedMemory[] {
  return arr(c.expected, `${p}.expected`).map((raw, i) => {
    const q = `${p}.expected[${i}]`;
    const e = obj(raw, q);
    return {
      text: str(e.value, `${q}.value`), category: categoryOf(e.type), certainty: optStr(e.certainty, `${q}.certainty`),
      evidenceMessageIds: strList(e.evidence_message_ids ?? [], `${q}.evidence_message_ids`),
      operation: optStr(e.operation, `${q}.operation`),
    };
  });
}

/** Proposals are what the scripted writer offered. They are never claimed to be stored. */
export function readProposals(c: Obj, p: string, caseId: string, scope: TenantScope, messages: Message[]): MemoryRecord[] {
  return arr(c.proposals, `${p}.proposals`).map((raw, i) => {
    const q = `${p}.proposals[${i}]`;
    const o = obj(raw, q);
    const messageId = str(o.message_id, `${q}.message_id`);
    const quote = optStr(o.quote, `${q}.quote`);
    const sources = strList(o.source_message_ids ?? [messageId], `${q}.source_message_ids`);
    return {
      id: `${caseId}:p${i + 1}`, scope, userId: null,
      conversationId: messages.find((m) => m.id === messageId)?.conversationId ?? null,
      engine: "ninai" as const, nativeId: null, category: null, kind: optStr(o.kind, `${q}.kind`),
      subject: optStr(o.subject, `${q}.subject`), text: str(o.value, `${q}.value`),
      certainty: optStr(o.certainty, `${q}.certainty`), status: "proposed" as const,
      evidence: sources.map((id) => ({ messageId: id, quote: id === messageId ? quote : null })),
      createdAt: null, updatedAt: null, effectiveAt: null, expiresAt: null, duration: null, supersededBy: null,
      supersedes: null, previousVersions: [], writerModel: null, storageOutcome: null, rejectionReason: null,
      retrievals: null, nativeMetadata: o, provenance: "offline_simulated" as const,
    };
  });
}
