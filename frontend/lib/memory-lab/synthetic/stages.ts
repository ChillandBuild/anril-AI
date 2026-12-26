// Turns "what happened" into the engine's own list of steps.
import { MEM0_STAGES, NINAI_STAGES, type Engine, type StageEvent, type StageId } from "../contract";

export function event(stage: StageId, over: Partial<StageEvent>): StageEvent {
  return {
    stage, status: "not_instrumented", summary: null, input: null, output: null, evidence: [], modelId: null, latencyMs: null,
    tokens: null, costInr: null, retries: null, error: null, decision: null, rejectionReason: null, billingOperationId: null, at: null,
    ...over,
  };
}

/** Every step of the engine once, in its own order. Steps nobody filled in stay "Not instrumented". */
export function complete(engine: Engine, known: StageEvent[]): StageEvent[] {
  const byStage = new Map(known.map((e) => [e.stage, e]));
  return (engine === "mem0_oss" ? MEM0_STAGES : NINAI_STAGES).map((s) => byStage.get(s) ?? event(s, {}));
}
