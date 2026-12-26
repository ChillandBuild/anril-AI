"use client";
// The path one message would take under the draft. A picture of the settings, not of anything running.
import { ArrowDown, ArrowRight } from "lucide-react";
import { stagesFor } from "@/lib/memory-lab/attribution";
import type { ConfigDraft } from "@/lib/memory-lab/config-draft";
import type { StageId } from "@/lib/memory-lab/contract";
import { STAGE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";

function timing(d: ConfigDraft) {
  if (d.extractionMode === "single") return "Runs on each message";
  const how = d.extractionMode === "batch" ? "Batch" : "Hybrid";
  return `${how}: ${d.batchSize} messages, ${d.inactivitySeconds} s quiet, ${d.maxWaitSeconds} s at most`;
}

function writers(d: ConfigDraft): string[] {
  if (d.writerMode === "single") return [modelLabel(d.writerModel)];
  const { semantic, episodic, procedural } = d.specialisedWriters;
  return semantic === episodic
    ? [`Facts and events: ${modelLabel(semantic)}`, `Instructions: ${modelLabel(procedural)}`]
    : [`Facts: ${modelLabel(semantic)}`, `Events: ${modelLabel(episodic)}`, `Instructions: ${modelLabel(procedural)}`];
}

function detail(stage: StageId, d: ConfigDraft): string[] {
  if (stage === "writer") return [...writers(d), timing(d)];
  if (stage === "native_extraction") return [modelLabel(d.nativeWriterModel)];
  if (stage === "embedding") return ["Gemini Embedding 2"];
  if (stage === "reply_generation") return [modelLabel(d.replyModel)];
  if (stage === "advisory_classification") return [d.advisoryClassification ? "On: adds a label only" : "Off"];
  return [];
}

export function Architecture({ draft }: { draft: ConfigDraft }) {
  const stages = stagesFor(draft.engine);
  return (
    <ol className="flex flex-col items-stretch gap-1 sm:flex-row sm:flex-wrap sm:items-center sm:gap-y-3">
      {stages.map((stage, i) => {
        const lines = detail(stage, draft);
        const off = stage === "advisory_classification" && !draft.advisoryClassification;
        return (
          <li key={stage} className="flex min-w-0 flex-col items-center gap-1 sm:flex-row">
            <div className={`w-full rounded-lg border px-3 py-2 text-sm sm:w-auto sm:max-w-[15rem] ${
              off ? "border-dashed border-border text-ink-muted" : lines.length ? "border-primary bg-primary-light text-ink" : "border-border bg-white text-ink"
            }`}>
              <p className="font-medium">{STAGE_LABEL[stage]}</p>
              {lines.map((line) => <p key={line} className="break-words text-xs text-ink-secondary">{line}</p>)}
            </div>
            {i < stages.length - 1 && (
              <>
                <ArrowDown size={14} aria-hidden className="shrink-0 text-ink-muted sm:hidden" />
                <ArrowRight size={14} aria-hidden className="hidden shrink-0 text-ink-muted sm:block" />
              </>
            )}
          </li>
        );
      })}
    </ol>
  );
}
