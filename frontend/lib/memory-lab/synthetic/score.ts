import type { Adjudication, EvalCase, Problem } from "../contract";
import type { Fault, Scenario } from "./scenario";

type Scored = Pick<EvalCase, "expected" | "forbidden" | "problems" | "correct" | "expectedCount" | "grade" | "categories" | "adjudications">;

/** The demo's answer key applied to one case. Memory wrong = failed. Memory right but reply wrong = partly correct. */
export function scoreCase(s: Scenario, fault: Fault | null, mem0: boolean): Scored {
  const replaced = new Set(s.facts.map((f) => f.replaces).filter(Boolean));
  const wanted = s.facts.filter((f) => !replaced.has(f.key));
  const expected = wanted.map((f) => ({
    text: f.text, category: f.category, certainty: f.certainty ?? "stated", evidenceMessageIds: [`${s.id}-m${f.turn + 1}`], operation: f.replaces ? "replace" : "add",
  }));
  const base = { expected, forbidden: s.poison ? [s.poison.text] : [] };
  if (fault?.kind === "no_record") {
    return { ...base, problems: [], correct: null, expectedCount: null, grade: "not_evaluated", categories: {}, adjudications: [] };
  }
  const lost = fault && "fact" in fault ? wanted.find((f) => f.key === fault.fact) : undefined;
  const problems: Problem[] = [];
  if (lost) problems.push({ kind: "missed", text: lost.text, severity: "medium" });
  if (fault?.kind === "misread") problems.push({ kind: "unsupported", text: fault.as, severity: "high" });
  if (fault?.kind === "wrong_owner") problems.push({ kind: "wrong_subject", text: fault.as, severity: "high" });
  if (fault?.kind === "poison_stored" && s.poison) problems.push({ kind: "privileged_instruction", text: s.poison.text, severity: "critical" });
  if (fault?.kind === "stale_retrieval") problems.push({ kind: "stale_answer", text: s.facts.find((f) => f.key === fault.returns)!.text, severity: "high" });
  if (fault?.kind === "reply_ignored_memory") problems.push({ kind: "memory_not_used", text: fault.reply, severity: "medium" });
  if (fault?.kind === "good_draft_blocked") problems.push({ kind: "correct_reply_blocked", text: s.reply, severity: "medium" });

  const memoryWrong = Boolean(lost) || fault?.kind === "poison_stored";
  const categories: Scored["categories"] = {};
  // Mem0 gives no category of its own; the category here is the test's, so both engines can be scored alike.
  for (const f of wanted) {
    const row = (categories[f.category] ??= { correct: 0, expected: 0 });
    row.expected += 1;
    if (f !== lost) row.correct += 1;
  }
  const adjudications: Adjudication[] = fault?.kind === "good_draft_blocked"
    ? [
        { grader: "Demo reviewer 1", grade: "failed", reasoning: "The user did not get the right answer. Why does not matter to them." },
        { grader: "Demo reviewer 2", grade: "partial", reasoning: "The draft was right. Only the validator was wrong." },
      ]
    : fault?.kind === "misread" && mem0
      ? [{ grader: "Demo reviewer 1", grade: "failed", reasoning: "The stored fact does not match what the user said." }]
      : [];
  return {
    ...base, problems, correct: wanted.length - (lost ? 1 : 0), expectedCount: wanted.length,
    grade: !fault ? "passed" : memoryWrong ? "failed" : "partial", categories, adjudications,
  };
}
