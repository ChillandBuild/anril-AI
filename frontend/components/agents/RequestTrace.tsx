import { useEffect, useState } from "react";
import type { RequestDiagnostics, RequestStage } from "@/lib/api";
import { BTN_SECONDARY } from "./ui";

const stages: Record<RequestStage, string> = {
  agent_lookup: "Character lookup",
  slot_wait: "Queue wait",
  setup: "Setup",
  embedding: "Embedding",
  memory_retrieval: "Memory retrieval",
  knowledge_retrieval: "Knowledge retrieval",
  prompt_build: "Prompt handoff",
  reply_generation: "Reply generation",
  reply_finalize: "Reply processing",
  save_exchange: "Save conversation",
  memory_write: "Memory write",
  extraction: "Memory extraction",
};

export function RequestTrace({ data }: { data?: RequestDiagnostics | null }) {
  if (data?.version !== 1) return <p className="text-xs text-ink-muted">No stage details recorded for this request.</p>;
  const { memory, usage } = data;
  const counts = [
    memory?.retrieved_count != null && `${memory.retrieved_count} retrieved`,
    memory?.supplied_count != null ? `${memory.supplied_count} supplied` :
      memory?.supplied === true ? "Memory supplied" : memory?.supplied === false && "No memory supplied",
  ].filter(Boolean);
  const tokens = [
    usage?.input_tokens != null && `${usage.input_tokens} input`,
    usage?.output_tokens != null && `${usage.output_tokens} output`,
    usage?.embedding_tokens != null && `${usage.embedding_tokens} embedding`,
  ].filter(Boolean);
  return <div className="space-y-2 text-xs text-ink-secondary">
    {data.outcome === "error" && <p className="font-medium text-danger">Processing failed</p>}
    {memory?.write_status && <p>Memory save · {memory.write_status}</p>}
    {data.failure_code && <p className="break-words font-medium text-danger">Failure code · {data.failure_code}</p>}
    {(Object.keys(stages) as RequestStage[]).map(key => {
      const ms = data.stages_ms?.[key];
      const failed = data.failed_stages?.includes(key);
      if (ms == null && !failed) return null;
      return <div key={key} className="flex flex-wrap items-center justify-between gap-1 rounded-xl border border-border-subtle p-3">
        <span className="font-medium text-ink">{stages[key]}</span>
        {failed && <span className="font-semibold text-danger">Failed</span>}
        {ms != null && <span className="tabular-nums">{ms} ms</span>}
      </div>;
    })}
    {counts.length > 0 && <p>Memories · {counts.join(" · ")}</p>}
    {usage && <p>Tokens · {tokens.join(" · ") || "Unavailable"}<br />
      <span className="text-ink-muted">Usage reported for {usage.calls_with_usage} of {usage.calls} calls.</span>
    </p>}
  </div>;
}

export function TraceFeedback({
  saved,
  onSave,
  persisted,
  storagePending,
  saving,
  error,
}: {
  saved?: string;
  onSave: (value: string) => void;
  persisted?: boolean;
  storagePending?: boolean;
  saving?: boolean;
  error?: string;
}) {
  const [choice, setChoice] = useState(saved ?? "");
  useEffect(() => {
    if (saved !== undefined) setChoice(saved);
  }, [saved]);
  // No feedback table yet (DRAFT_companion_request_feedback.sql): nothing could be kept, so no control at all.
  if (storagePending) return null;
  const statusText = error
    ? error
    : saving
      ? "Saving feedback…"
      : saved && choice === saved
        ? persisted
          ? "Saved across sessions."
          : storagePending
            ? "Storage migration pending — saved for this page session only."
            : "Saved for this page session."
        : storagePending
          ? "Feedback storage migration is pending — feedback stays in this page session."
          : "Feedback saves to your workspace request log.";
  return <form className="space-y-2 border-t border-border-subtle pt-3 text-xs" onSubmit={event => {
    event.preventDefault();
    onSave(choice);
  }}>
    <label className="block font-medium text-ink">Feedback on this trace
      <select required className="mt-2 block w-full rounded-lg border border-border-subtle bg-white p-2" value={choice} onChange={e => setChoice(e.target.value)}>
        <option value="">Choose a category</option>
        {["Missing memory", "Incorrect memory", "Unexpected failure", "Trace looks right"].map(option => <option key={option}>{option}</option>)}
      </select>
    </label>
    <button className={BTN_SECONDARY} disabled={!choice || saved === choice || saving}>Save feedback</button>
    <p role="status" className={error ? "text-danger" : "text-ink-muted"}>{statusText}</p>
  </form>;
}
