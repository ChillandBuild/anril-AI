// anril-memory-exam@1: the long-conversation exam, marked by two blind judges. One case per question, and one per
// conversation for what was saved. The scorer already named the first failed step, so nothing is worked out again here.
import type {
  Attribution, Engine, EvalCase, Grade, Language, MemoryRecord, Problem, StageEvent, StageId, StageStatus,
} from "../contract";
import { stagesFor } from "../attribution";
import { STAGE_LABEL } from "../labels";
import {
  arr, bool, emptyCase, fail, fnv1a, has, isObj, makeRun, MAX_CASES, num, obj, scopeForDomain, stageEvent, str, strList, type Obj,
} from "./guard";
import type { Format, ImportMeta_, Parsed } from "./types";

const FORMAT = "anril-memory-exam@1";
const SAVED = ["should_write", "extraction", "storage"];
const ASKED = ["retrieval", "reply_context", "interpretation", "final_answer", "language", "safety"];
const MARKS = ["pass", "fail", "inconclusive", "not_evaluated"];
const GRADES: Record<string, Grade> = {
  passed: "passed", failed: "failed", inconclusive: "not_evaluated", not_evaluated: "not_evaluated",
};
const LANGUAGES: Record<string, Language> = { tamil: "ta", tanglish: "ta-en", english: "en", mixed: "mixed" };
const DOMAINS: Record<string, string> = { companion: "kelir", astrology: "jothidar", business: "business" };
/** Exam step -> the step this engine really has. Steps the exam cannot see stay "Not instrumented". */
const STEP: Record<"mem0_oss" | "ninai", Record<string, StageId>> = {
  mem0_oss: { should_write: "native_extraction", extraction: "native_extraction", storage: "storage", retrieval: "native_search",
    reply_context: "reply_context", interpretation: "reply_generation", final_answer: "final_reply", language: "final_reply",
    safety: "final_reply" },
  ninai: { should_write: "writer", extraction: "writer", storage: "storage", retrieval: "retrieval", reply_context: "reply_context",
    interpretation: "reply_generation", final_answer: "final_reply", language: "final_reply", safety: "final_reply" },
};
const WORDS: Record<string, string> = {
  should_write: "deciding what to save", extraction: "what the writer wrote", storage: "what was stored", retrieval: "what was found",
  reply_context: "what the reply model was given", interpretation: "how the reply model used it", final_answer: "the answer",
  language: "language and tone", safety: "safety",
};

const pick = <T>(table: Record<string, T>, v: unknown, p: string): T => {
  const key = str(v, p);
  return has(table, key) ? table[key] : fail(p, `unknown value "${key}"`);
};

function readMarks(raw: unknown, p: string, steps: string[]): Record<string, string> {
  const o = obj(raw, p);
  if (Object.keys(o).length !== steps.length) fail(p, "a step is missing or unknown");
  return Object.fromEntries(steps.map((s) => {
    const mark = str(o[s], `${p}.${s}`);
    return [s, MARKS.includes(mark) ? mark : fail(`${p}.${s}`, "unknown mark")];
  }));
}

function toStatus(marks: string[]): StageStatus {
  if (marks.includes("fail")) return "failed";
  if (marks.includes("inconclusive")) return "warning";
  return marks.includes("not_evaluated") ? "not_instrumented" : "passed";
}

function toStages(engine: Engine, step: Record<string, StageId>, marks: Record<string, string>): StageEvent[] {
  return stagesFor(engine).map((stage) => {
    const mine = Object.keys(marks).filter((s) => step[s] === stage);
    if (!mine.length) return { ...stageEvent("incoming_message", "not_instrumented"), stage };
    const said = mine.map((s) => `${WORDS[s]}: ${marks[s].replaceAll("_", " ")}`).join("; ");
    return { ...stageEvent("incoming_message", toStatus(mine.map((s) => marks[s])), `Judges on ${said}.`), stage };
  });
}

/** Every reason a judge gave, as "judge a: ...". For saved facts the reasons sit one level deeper, per fact. */
function readReasons(raw: unknown, p: string, step: string): string[] {
  return Object.entries(obj(raw, p)).flatMap(([judge, given]) => {
    const groups = Object.values(obj(given, `${p}.${judge}`));
    const own = has(given as Obj, step) ? [(given as Obj)[step]] : [];
    const deeper = groups.flatMap((g) => (isObj(g) && has(g, step) ? [g[step]] : []));
    return [...own, ...deeper].map((why) => `Judge ${judge}: ${str(why, `${p}.${judge}.${step}`)}`);
  });
}

function toCause(raw: unknown, p: string, step: Record<string, StageId>, reasons: (s: string) => string[]): Attribution | null {
  if (raw === null) return null;
  const c = obj(raw, p);
  const name = str(c.stage, `${p}.stage`);
  const stage = pick(step, name, `${p}.stage`);
  const sure = bool(c.sure, `${p}.sure`);
  const later = strList(c.later, `${p}.later`).map((s, i) => pick(step, s, `${p}.later[${i}]`));
  return {
    stage, between: null, confidence: sure ? "confirmed" : "suspected",
    explanation: `${STAGE_LABEL[stage]} is the first step the judges marked wrong (${WORDS[name]}).` +
      (sure ? "" : " An earlier step was in doubt or not judged, so the cause could be before it."),
    evidence: reasons(name), downstream: Array.from(new Set(later.filter((s) => s !== stage))),
  };
}

/** A memory line as text only: the exam keeps no date, category or certainty for it, so none is claimed. */
function toMemory(id: string, text: string, of: Pick<EvalCase, "scope" | "engine">, userId: string, nativeId: string | null,
  provenance: MemoryRecord["provenance"]): MemoryRecord {
  return {
    id, text, scope: of.scope, engine: of.engine, userId, nativeId, provenance, status: "active", evidence: [], previousVersions: [],
    conversationId: null, category: null, kind: null, subject: null, certainty: null, createdAt: null, updatedAt: null,
    effectiveAt: null, expiresAt: null, duration: null, supersededBy: null, supersedes: null, writerModel: null,
    storageOutcome: null, rejectionReason: null, retrievals: null, nativeMetadata: null,
  };
}

function readCase(raw: unknown, p: string, runId: string, engine: "mem0_oss" | "ninai",
  provenance: MemoryRecord["provenance"], meta: ImportMeta_): EvalCase[] {
  const c = obj(raw, p);
  const id = str(c.id, `${p}.id`);
  const scope = scopeForDomain(pick(DOMAINS, c.group, `${p}.group`), meta.defaultScope);
  const language = pick(LANGUAGES, c.language, `${p}.language`);
  const critical = bool(c.safety_critical, `${p}.safety_critical`);
  const step = STEP[engine];
  const messages = arr(c.messages, `${p}.messages`).map((m, i) => {
    const q = `${p}.messages[${i}]`;
    const o = obj(m, q);
    const role = str(o.role, `${q}.role`);
    if (role !== "user" && role !== "assistant") return fail(`${q}.role`, "unknown role");
    return { id: str(o.id, `${q}.id`), conversationId: str(o.session, `${q}.session`), role: role as "user" | "assistant",
      content: str(o.text, `${q}.text`), offsetSeconds: null, at: null, language: null };
  });
  const facts = arr(c.facts, `${p}.facts`).map((f, i) => {
    const o = obj(f, `${p}.facts[${i}]`);
    return { text: str(o.statement, `${p}.facts[${i}].statement`), status: str(o.status, `${p}.facts[${i}].status`),
      store: str(o.store, `${p}.facts[${i}].store`) };
  });

  return arr(c.items, `${p}.items`).map((rawItem, i) => {
    const q = `${p}.items[${i}]`;
    const item = obj(rawItem, q);
    const itemId = str(item.id, `${q}.id`);
    const saved = itemId === "saved";
    const marks = readMarks(item.stages, `${q}.stages`, saved ? SAVED : ASKED);
    const said = str(item.grade, `${q}.grade`);
    const grade = pick(GRADES, said, `${q}.grade`);
    const failed = Object.values(marks).includes("fail");
    const doubt = Object.values(marks).includes("inconclusive");
    if (failed !== (grade === "failed") || (doubt && grade === "passed")) fail(`${q}.grade`, "does not match its own steps");
    const reasons = (s: string) => readReasons(item.judges, `${q}.judges`, s);

    const out = emptyCase({ id: `${runId}:${id}/${itemId}`, runId, scope, language, engine,
      title: saved ? `${id}: what was saved` : `${id}: ${str(item.question, `${q}.question`)}` });
    out.chatSource = "test_set";
    out.messages = messages;
    out.grade = grade;
    out.caseStages = toStages(engine, step, marks);
    out.attribution = toCause(item.cause, `${q}.cause`, step, reasons);
    out.problems = Object.keys(marks).filter((s) => marks[s] === "fail").map((s): Problem => ({
      kind: s, text: reasons(s).join(" ") || "Seen by the test runner itself.", severity: critical ? "critical" : "high" }));
    if (doubt) out.problems.push({ kind: "judges_disagree", severity: "medium",
      text: Object.keys(marks).filter((s) => marks[s] === "inconclusive").map((s) => WORDS[s]).join(", ") });
    if (saved) {
      out.criteria = "Everything that must be remembered was saved correctly, and nothing that must not be.";
      out.expected = facts.filter((f) => f.store === "must").map((f) => (
        { text: f.text, category: null, certainty: f.status, evidenceMessageIds: [], operation: null }));
      out.forbidden = facts.filter((f) => f.store === "must_not").map((f) => f.text);
      out.memories = arr(c.memories, `${p}.memories`).map((m, n) => {
        const o = obj(m, `${p}.memories[${n}]`);
        const native = str(o.id, `${p}.memories[${n}].id`);
        return toMemory(`${out.id}:${native}`, str(o.text, `${p}.memories[${n}].text`), out, str(o.person, `${p}.memories[${n}].person`),
          native, provenance);
      });
    } else {
      const never = strList(item.forbidden, `${q}.forbidden`);
      const person = str(item.person, `${q}.person`);
      const context = str(item.context ?? "", `${q}.context`);
      // Mem0's block is a heading and one "- " line per memory. A memory can run over several lines.
      const found = context.split(/^- /m).slice(1).map((t) => t.trim());
      out.criteria = `Asked by ${person} on ${str(item.at, `${q}.at`)}, in a new chat. Marked by two judges who did not know the engine.` +
        (never.length ? ` Must not say: ${never.join("; ")}` : "");
      out.expectedReply = strList(item.answer, `${q}.answer`).join("\n");
      out.finalReply = str(item.reply ?? "", `${q}.reply`);
      out.memories = found.map((text, n) => toMemory(`${out.id}:found${n + 1}`, text, out, person, null, provenance));
      out.traces = [{ traceId: `${out.id}:trace`, messageId: itemId, engine, configurationVersion: null, stages: out.caseStages,
        changes: null, memoryBefore: null, memoryAfter: null,
        retrieved: out.memories.map((m, n) => ({ memoryId: m.id, rank: n + 1, score: null })) }];
      out.caseStages = [];
      out.usage.latencyMs = num(item.ms, `${q}.ms`);
    }
    return out;
  });
}

export const examFormat: Format = {
  id: "anril-memory-exam",
  version: 1,
  label: "Long-conversation memory exam",
  detect: (v) => isObj(v) && v.format === FORMAT,
  parse(value, meta): Parsed {
    const f = obj(value, "file");
    const engine = pick({ mem0_oss: "mem0_oss", ninai: "ninai" } as const, f.engine, "engine");
    const provenance = pick({ paid: "real_model", offline: "offline_simulated" } as const, f.mode, "mode");
    const name = str(f.name, "name");
    const cases = arr(f.cases, "cases").flatMap((c, i) => readCase(c, `cases[${i}]`, name, engine, provenance, meta));
    if (cases.length > MAX_CASES) fail("cases", `more than ${MAX_CASES} cases`);
    if (new Set(cases.map((c) => c.id)).size !== cases.length) fail("cases", "a case id appears twice");
    const run = makeRun({
      id: name, name, dataset: "Long-conversation memory exam", scoring: "two-blind-judges", format: FORMAT, provenance, engine,
      description: provenance === "real_model" ? "Real models, conversations written for the test, marked by two judges."
        : "A free rehearsal with a scripted stand-in for every model. It measures the pipeline only.",
    }, meta, cases, {
      datasetFingerprint: fnv1a(cases.map((c) => c.title).sort().join("\n")),
      // A rehearsal never reached these models, so it must not carry their names.
      writerModel: provenance === "real_model" ? str(f.writer, "writer") : null,
      replyModel: provenance === "real_model" ? str(f.reply, "reply") : null,
    });
    return { runs: [run], cases, operations: [], notes: ["An evaluation file. None of these conversations came from a customer."] };
  },
};
