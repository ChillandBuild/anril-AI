"use client";
import { useState } from "react";
import { Plus, Search, Trash2 } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  playgroundSetupsApi,
  type SearchMemoriesResponse,
  type SetupSide,
} from "@/lib/playgroundSetupsApi";
import { DEFAULT_CATEGORY_LABELS } from "@/components/agents/MemoryRetrievalPanel";
import { BTN_PRIMARY, BTN_SECONDARY, CARD, Field, INPUT } from "@/components/agents/ui";
import type { SetupsStore, Snapshot } from "@/components/agents/playgroundSetupsStore";

interface ScriptTurn {
  role: "user" | "assistant";
  content: string;
}

const DEFAULT_TURNS: ScriptTurn[] = [
  { role: "user", content: "" },
  { role: "assistant", content: "" },
];

/**
 * Dedicated "Add Memories" mode inside Memory Playground.
 * Supports editable customer/assistant turns (Turns or JSON mode), isolated strictly
 * within the active Playground setup session. Never writes to live customer memory.
 */
export function AddMemoriesMode({
  store,
  snap,
}: {
  store: SetupsStore;
  snap: Snapshot;
}) {
  const [editorMode, setEditorMode] = useState<"turns" | "json">("turns");
  const [turns, setTurns] = useState<ScriptTurn[]>(DEFAULT_TURNS);
  const [jsonText, setJsonText] = useState(JSON.stringify(DEFAULT_TURNS, null, 2));
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [sentCount, setSentCount] = useState<number | null>(null);

  const session = snap.session;

  const switchMode = (next: "turns" | "json") => {
    setJsonError(null);
    if (next === "json") {
      setJsonText(JSON.stringify(turns, null, 2));
      setEditorMode("json");
      return;
    }
    try {
      const parsed = JSON.parse(jsonText);
      if (!Array.isArray(parsed) || !parsed.every((t) => t && (t.role === "user" || t.role === "assistant") && typeof t.content === "string")) {
        setJsonError("JSON must be an array of { role: \"user\" | \"assistant\", content: string } objects.");
        return;
      }
      setTurns(parsed);
      setEditorMode("turns");
    } catch {
      setJsonError("Invalid JSON syntax. Fix it before switching back to Turns.");
    }
  };

  const runTurns = async () => {
    if (!session) return;
    setRunError(null);
    setJsonError(null);
    let activeTurns = turns;
    if (editorMode === "json") {
      try {
        const parsed = JSON.parse(jsonText);
        if (
          !Array.isArray(parsed) ||
          !parsed.every(
            (t) => t && (t.role === "user" || t.role === "assistant") && typeof t.content === "string",
          )
        ) {
          throw new Error('JSON must be an array of { role: "user" | "assistant", content: string } objects.');
        }
        activeTurns = parsed;
      } catch (err) {
        setJsonError(err instanceof Error ? err.message : "Invalid JSON.");
        return;
      }
    }
    const customerTurns = activeTurns.filter((t) => t.role === "user" && t.content.trim().length > 0);
    if (!customerTurns.length) {
      setRunError("Add at least one customer message to run through the isolated test session.");
      return;
    }
    setRunning(true);
    setSentCount(0);
    let sent = 0;
    try {
      for (const turn of customerTurns) {
        const ok = await store.send(turn.content.trim());
        if (!ok) {
          setRunError("The test session could not accept the next message right now (busy or not started).");
          break;
        }
        sent += 1;
        setSentCount(sent);
      }
      store.refreshActivity();
    } catch (err) {
      setRunError(err instanceof Error ? err.message : "Could not run test conversation.");
    } finally {
      setRunning(false);
    }
  };

  if (!session) {
    return (
      <section className={cn(CARD, "space-y-2 p-5 text-sm text-ink-secondary")} data-testid="add-memories-mode">
        <h3 className="font-semibold text-ink">Add Memories</h3>
        <p className="text-xs">
          Start an isolated test session in <strong>Try other models</strong> first (choosing your memory engine, writer, and reply model). Once ready, edit and run multi-turn customer/assistant conversations here without affecting live customers.
        </p>
      </section>
    );
  }

  return (
    <section className={cn(CARD, "space-y-4")} data-testid="add-memories-mode">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-ink">Add Memories · Editable conversation</h3>
          <p className="mt-0.5 text-xs text-ink-secondary">
            Edit customer and assistant turns below. Customer messages run through your isolated Playground session (assistant turns serve as script notes only; replies are generated live).
          </p>
        </div>
        <div className="flex gap-1 rounded-xl bg-surface-mid p-1" role="group" aria-label="Conversation editor mode">
          {(["turns", "json"] as const).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={editorMode === m}
              onClick={() => switchMode(m)}
              className={cn(
                "rounded-lg px-2.5 py-1 text-xs font-medium uppercase",
                editorMode === m ? "bg-white text-ink shadow-sm" : "text-ink-secondary hover:text-ink",
              )}
            >
              {m}
            </button>
          ))}
        </div>
      </div>

      {editorMode === "turns" ? (
        <div className="space-y-2.5">
          {turns.map((turn, idx) => (
            <div key={idx} className="flex flex-col gap-2 rounded-xl border border-border-subtle p-3 sm:flex-row sm:items-start">
              <select
                aria-label={`Turn ${idx + 1} speaker`}
                value={turn.role}
                onChange={(e) =>
                  setTurns((prev) =>
                    prev.map((t, i) => (i === idx ? { ...t, role: e.target.value as "user" | "assistant" } : t)),
                  )
                }
                className="rounded-lg border border-border-subtle bg-white px-2.5 py-1.5 text-xs font-medium text-ink sm:w-32"
              >
                <option value="user">Customer</option>
                <option value="assistant">Assistant</option>
              </select>
              <textarea
                aria-label={`Turn ${idx + 1} message`}
                rows={2}
                value={turn.content}
                onChange={(e) =>
                  setTurns((prev) => prev.map((t, i) => (i === idx ? { ...t, content: e.target.value } : t)))
                }
                placeholder={turn.role === "user" ? "e.g., En peru Arul illa. Arulmozhi nu koopidu." : "Optional sample assistant reply"}
                className={cn(INPUT, "flex-1 resize-y text-xs")}
              />
              <button
                type="button"
                disabled={turns.length <= 1}
                aria-label={`Remove turn ${idx + 1}`}
                onClick={() => setTurns((prev) => prev.filter((_, i) => i !== idx))}
                className="self-end rounded-lg p-1.5 text-ink-muted hover:bg-surface-mid hover:text-danger disabled:opacity-30 sm:self-start"
              >
                <Trash2 size={14} aria-hidden="true" />
              </button>
            </div>
          ))}
          <button
            type="button"
            onClick={() => setTurns((prev) => [...prev, { role: "user", content: "" }])}
            className={BTN_SECONDARY}
          >
            <Plus size={14} aria-hidden="true" />
            Add turn
          </button>
        </div>
      ) : (
        <textarea
          aria-label="Conversation JSON"
          rows={9}
          spellCheck={false}
          value={jsonText}
          onChange={(e) => setJsonText(e.target.value)}
          className={cn(INPUT, "w-full font-mono text-xs")}
        />
      )}

      {jsonError && <p className="text-xs text-danger" role="alert">{jsonError}</p>}
      {runError && <p className="text-xs text-danger" role="alert">{runError}</p>}
      {sentCount !== null && !running && (
        <p className="text-xs text-success" role="status">
          Sent {sentCount} customer message{sentCount === 1 ? "" : "s"} to the isolated test session. Check stored memories in Try other models.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={running || !!snap.busy}
          onClick={() => void runTurns()}
          className={BTN_PRIMARY}
        >
          {running ? "Running turns..." : "Run conversation in test session"}
        </button>
        <span className="text-xs text-ink-muted">
          Uses your selected Playground models (standard provider charges apply to this isolated session only).
        </span>
      </div>
    </section>
  );
}

/**
 * Dedicated "Search Memories" mode inside Memory Playground.
 * Exposes all Phase 4 retrieval/decay tuning knobs against one isolated setup side
 * with zero extra AI calls (local word/hybrid/rerank/decay search).
 */
export function SearchMemoriesMode({
  store,
  snap,
}: {
  store: SetupsStore;
  snap: Snapshot;
}) {
  const session = snap.session;
  const [side, setSide] = useState<SetupSide>(session?.sides[0]?.side ?? "s");
  const [query, setQuery] = useState("");
  const [maxResults, setMaxResults] = useState(8);
  const [minRelevance, setMinRelevance] = useState(0);
  const [hybridEnabled, setHybridEnabled] = useState(true);
  const [semanticWeight, setSemanticWeight] = useState(0.7);
  const [rerankEnabled, setRerankEnabled] = useState(true);
  const [crossLanguageEnabled, setCrossLanguageEnabled] = useState(true);
  const [latestValidOnly, setLatestValidOnly] = useState(true);
  const [decayEnabled, setDecayEnabled] = useState(false);
  const [categories, setCategories] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [response, setResponse] = useState<SearchMemoriesResponse | null>(null);

  if (!session) {
    return (
      <section className={cn(CARD, "space-y-2 p-5 text-sm text-ink-secondary")} data-testid="search-memories-mode">
        <h3 className="font-semibold text-ink">Search Memories</h3>
        <p className="text-xs">
          Start an isolated test session in <strong>Try other models</strong> first. You can then tune result count, relevance threshold, reranking, hybrid search, decay, and latest-valid filtering over that session&apos;s memories at zero AI cost.
        </p>
      </section>
    );
  }

  const activeSide = session.sides.some((s) => s.side === side) ? side : session.sides[0].side;

  const runSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const res = await playgroundSetupsApi.searchMemories(store.characterId, session.id, activeSide, {
        query: query.trim(),
        max_results: maxResults,
        min_relevance: minRelevance,
        hybrid_enabled: hybridEnabled,
        hybrid_semantic_weight: semanticWeight,
        rerank_enabled: rerankEnabled,
        cross_language_enabled: crossLanguageEnabled,
        latest_valid_only: latestValidOnly,
        decay_enabled: decayEnabled,
        categories,
      });
      setResponse(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not search test memories.");
    } finally {
      setLoading(false);
    }
  };

  const toggleCat = (cat: string) =>
    setCategories((prev) => (prev.includes(cat) ? prev.filter((c) => c !== cat) : [...prev, cat]));

  return (
    <section className={cn(CARD, "space-y-4")} data-testid="search-memories-mode">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-ink">Search Memories · Retrieval tuning</h3>
          <p className="mt-0.5 text-xs text-ink-secondary">
            Test retrieval filters and ranking against this isolated Playground session (0 AI calls).
          </p>
        </div>
        {session.sides.length > 1 && (
          <div className="flex gap-1 rounded-xl bg-surface-mid p-1" role="group" aria-label="Setup side">
            {session.sides.map((s) => (
              <button
                key={s.side}
                type="button"
                aria-pressed={activeSide === s.side}
                onClick={() => setSide(s.side)}
                className={cn(
                  "rounded-lg px-2.5 py-1 text-xs font-medium",
                  activeSide === s.side ? "bg-white text-ink shadow-sm" : "text-ink-secondary hover:text-ink",
                )}
              >
                {s.side === "s" ? "Setup" : `Config ${s.side.toUpperCase()}`}
              </button>
            ))}
          </div>
        )}
      </div>

      <form onSubmit={(e) => void runSearch(e)} className="space-y-4">
        <div className="flex flex-wrap gap-2">
          <input
            type="text"
            aria-label="Search query"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search isolated test memories (leave blank to inspect all)..."
            className={cn(INPUT, "min-w-[220px] flex-1 text-sm")}
          />
          <button type="submit" disabled={loading} className={BTN_PRIMARY}>
            <Search size={14} aria-hidden="true" />
            {loading ? "Searching..." : "Search"}
          </button>
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          <Field id="pg-search-max" label="Max results">
            <input
              id="pg-search-max"
              type="number"
              min={1}
              max={50}
              value={maxResults}
              onChange={(e) => setMaxResults(Math.min(50, Math.max(1, Number(e.target.value) || 8)))}
              className={INPUT}
            />
          </Field>
          <Field id="pg-search-min" label="Min relevance">
            <input
              id="pg-search-min"
              type="number"
              min={0}
              max={1}
              step={0.05}
              value={minRelevance}
              onChange={(e) => setMinRelevance(Math.min(1, Math.max(0, Number(e.target.value) || 0)))}
              className={INPUT}
            />
          </Field>
          <Field
            id="pg-search-weight"
            label="Semantic weight (live replies only)"
            hint="Disabled in local word search (0 AI calls, no embeddings)."
          >
            <input
              id="pg-search-weight"
              type="range"
              min={0}
              max={1}
              step={0.05}
              disabled
              value={semanticWeight}
              onChange={(e) => setSemanticWeight(Number(e.target.value))}
              className="w-full accent-primary disabled:opacity-40"
            />
          </Field>
        </div>

        <div className="flex flex-wrap gap-3 text-xs">
          {[
            ["Hybrid search", hybridEnabled, setHybridEnabled],
            ["Rerank", rerankEnabled, setRerankEnabled],
            ["Cross-language", crossLanguageEnabled, setCrossLanguageEnabled],
            ["Latest valid only", latestValidOnly, setLatestValidOnly],
            ["Ranking decay", decayEnabled, setDecayEnabled],
          ].map(([label, checked, setter]) => (
            <label key={label as string} className="inline-flex items-center gap-1.5 rounded-lg border border-border-subtle px-2.5 py-1.5">
              <input
                type="checkbox"
                checked={checked as boolean}
                onChange={(e) => (setter as (v: boolean) => void)(e.target.checked)}
                className="accent-primary"
              />
              <span>{label as string}</span>
            </label>
          ))}
        </div>

        <div className="flex flex-wrap gap-1.5">
          {DEFAULT_CATEGORY_LABELS.map((cat) => {
            const active = categories.includes(cat);
            return (
              <button
                key={cat}
                type="button"
                aria-pressed={active}
                onClick={() => toggleCat(cat)}
                className={cn(
                  "rounded-full border px-2.5 py-0.5 text-[11px] font-medium capitalize",
                  active
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
                )}
              >
                {cat.replace(/_/g, " ")}
              </button>
            );
          })}
        </div>
      </form>

      {error && <p className="text-xs text-danger" role="alert">{error}</p>}

      {response && (
        <div className="space-y-2 border-t border-border-subtle pt-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 text-ink-muted">
            <span>
              {response.results.length} matched of {response.total_stored} stored
            </span>
            <span>{response.note}</span>
          </div>
          {response.results.length === 0 ? (
            <p className="py-2 text-ink-secondary">No test memories matched those filters.</p>
          ) : (
            <ul className="space-y-2">
              {response.results.map((r) => (
                <li key={r.id} className="rounded-xl border border-border-subtle p-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <p className="text-sm text-ink">{r.text}</p>
                    <span className="rounded-full bg-primary/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary">
                      score {r.score.toFixed(3)}
                    </span>
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                    {r.categories.map((cat) => (
                      <span
                        key={cat}
                        className="rounded-full bg-surface-mid px-2 py-0.5 text-[10px] font-medium capitalize text-ink-secondary"
                      >
                        {cat.replace(/_/g, " ")}
                      </span>
                    ))}
                    {r.date && <span className="text-[11px] text-ink-muted">{r.date.slice(0, 10)}</span>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
