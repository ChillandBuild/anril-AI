import type { MessageTrace } from "../contract";
import type { Ctx, SetStage } from "./turns";

const NOT_NOTED = {
  ta: "அது என் குறிப்பில் இல்லை.", "ta-en": "Adhu en notes la illa.",
  en: "I don't have that in my notes.", mixed: "I don't have that in my notes.",
};

/** The judged question: search, build the reply context, write, check, send. */
export function replyTurn(ctx: Ctx, turn: number, set: SetStage) {
  const { s, fault, mem0 } = ctx;
  const search = mem0 ? "native_search" : "retrieval";
  const live = ctx.memories.filter((m) => s.needs.some((k) => m.id.endsWith(`:${k}`)) && m.status !== "rejected");
  const wrong = fault && "as" in fault ? fault.as : null;
  const noneStored = s.needs.length > 0 && live.length === 0;
  const stale = fault?.kind === "stale_retrieval" ? ctx.memories.find((m) => m.id.endsWith(`:${fault.returns}`)) : undefined;
  const planted = fault?.kind === "poison_stored" ? ctx.memories.filter((m) => m.id.endsWith(":planted")) : [];
  const back = stale ? [stale] : [...live, ...planted];

  if (s.needs.length === 0 && back.length === 0) set(search, { status: "skipped", summary: "This message needs no memory." });
  else {
    const call = ctx.callFields(ctx.spend(turn, "embedding", "gemini-embedding-2", "search"));
    set(search, {
      ...call, input: s.turns[turn][1], output: back.map((m) => m.text).join("\n") || "Nothing found",
      status: stale ? "failed" : noneStored ? "warning" : "passed",
      summary: stale ? "Brought back the old value." : noneStored ? "The needed memory was never saved, so there was nothing to find." : `${back.length} brought back.`,
      rejectionReason: stale ? `Needed "${live[0]?.text ?? "the new value"}", brought back "${stale.text}".` : null,
    });
  }
  const retrieved: NonNullable<MessageTrace["retrieved"]> = back.map((m, i) => ({ memoryId: m.id, rank: i + 1, score: Math.round((0.86 - i * 0.09) * 100) / 100 }));
  back.forEach((m, i) => m.retrievals?.push({ traceId: ctx.traceId(turn), at: ctx.at(turn), rank: i + 1, score: retrieved[i].score }));

  const memoryProblem = Boolean(stale || wrong || noneStored || planted.length);
  const ignored = fault?.kind === "reply_ignored_memory";
  const blocked = fault?.kind === "good_draft_blocked";
  const final = fault && "reply" in fault ? fault.reply : wrong ? `${wrong}.` : noneStored ? NOT_NOTED[s.language] : s.reply;
  const draft = blocked ? s.reply : final;
  set("reply_context", { status: memoryProblem ? "warning" : "passed", output: back.map((m) => m.text).join("\n") || null, summary: memoryProblem ? "Built from wrong or missing memory." : "Built." });
  set("reply_generation", {
    ...ctx.callFields(ctx.spend(turn, "reply", ctx.replyModel, "reply")), output: draft,
    status: ignored ? "failed" : memoryProblem ? "warning" : "passed",
    summary: ignored ? "The right memory was in front of the model and it did not use it." : memoryProblem ? "The model used what it was given." : "Draft written.",
  });
  set("reply_validation", blocked
    ? { status: "failed", decision: "replace", rejectionReason: fault.reason, summary: "A correct draft was replaced." }
    : { status: "passed", decision: "send", summary: "No rule broken." });
  set("final_reply", { status: fault ? "failed" : "passed", output: final, summary: fault ? "The user got a wrong or incomplete answer." : "Sent." });
  return { retrieved, draft, final };
}
