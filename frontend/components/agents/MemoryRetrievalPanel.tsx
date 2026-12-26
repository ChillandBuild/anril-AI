"use client";
import { useState } from "react";
import { Lock, Plus, Sparkles, X } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  agentConfigApi,
  type AssistCategoriesResponse,
  type MemoryCategoriesConfig,
  type MemoryDecayConfig,
  type RetrievalConfig,
} from "@/lib/agentConfigApi";
import { BTN_SECONDARY, CARD, Field, INPUT } from "@/components/agents/ui";
import { SwitchPill } from "@/components/ui/controls";

export const DEFAULT_CATEGORY_LABELS = [
  "personal",
  "family",
  "work",
  "location",
  "education",
  "health",
  "preferences",
  "events",
  "goals",
  "boundaries",
  "finance",
  "follow_up",
] as const;

const MAX_CUSTOM_CATEGORIES = 30;
const MAX_CATEGORY_LENGTH = 48;

export interface MemoryRetrievalPanelProps {
  agentId?: string;
  writerModelId?: string | null;
  categories: MemoryCategoriesConfig;
  retrieval: RetrievalConfig;
  decay: MemoryDecayConfig;
  disabled?: boolean;
  onCategoriesChange: (next: MemoryCategoriesConfig) => void;
  onRetrievalChange: (next: RetrievalConfig) => void;
  onDecayChange: (next: MemoryDecayConfig) => void;
}

/**
 * Approved Codex layout for Memory categories, Retrieval tuning, and Ranking decay.
 * Every control maps 1:1 to persisted backend fields in AgentConfig (all reversible and off by default).
 * Phase 5 (Relationship graph & Automatic customer profiles) stays explicitly locked.
 */
export function MemoryRetrievalPanel({
  agentId,
  writerModelId,
  categories,
  retrieval,
  decay,
  disabled = false,
  onCategoriesChange,
  onRetrievalChange,
  onDecayChange,
}: MemoryRetrievalPanelProps) {
  const [newCategory, setNewCategory] = useState("");
  const [categoryError, setCategoryError] = useState<string | null>(null);
  const [suggestOpen, setSuggestOpen] = useState(false);
  const [suggestBrief, setSuggestBrief] = useState("");
  const [suggestLoading, setSuggestLoading] = useState(false);
  const [suggestError, setSuggestError] = useState<string | null>(null);
  const [suggestResult, setSuggestResult] = useState<AssistCategoriesResponse | null>(null);
  const [selectedSuggested, setSelectedSuggested] = useState<string[]>([]);

  const handleSuggestCategories = async () => {
    if (!agentId) return;
    setSuggestError(null);
    setSuggestResult(null);
    setSelectedSuggested([]);
    if (!suggestBrief.trim()) {
      setSuggestError("Describe your business before requesting category suggestions.");
      return;
    }
    setSuggestLoading(true);
    try {
      const res = await agentConfigApi.suggestCategories(agentId, {
        business_brief: suggestBrief.trim(),
        existing_categories: [...DEFAULT_CATEGORY_LABELS, ...categories.custom_categories],
        writer_model_id: writerModelId ?? null,
      });
      setSuggestResult(res);
    } catch (err) {
      setSuggestError(err instanceof Error ? err.message : "Could not suggest categories.");
    } finally {
      setSuggestLoading(false);
    }
  };

  const applySuggestedCategories = () => {
    if (!selectedSuggested.length) return;
    const merged = Array.from(new Set([...categories.custom_categories, ...selectedSuggested])).slice(
      0,
      MAX_CUSTOM_CATEGORIES,
    );
    onCategoriesChange({ ...categories, enabled: true, custom_categories: merged });
    setSelectedSuggested([]);
    setSuggestResult(null);
    setSuggestOpen(false);
  };

  const addCustomCategory = () => {
    const trimmed = newCategory.trim().toLowerCase().replace(/\s+/g, "_");
    if (!trimmed) return;
    if (trimmed.length > MAX_CATEGORY_LENGTH) {
      setCategoryError(`Category names must be ${MAX_CATEGORY_LENGTH} characters or fewer.`);
      return;
    }
    if (categories.custom_categories.includes(trimmed)) {
      setCategoryError("That custom category is already added.");
      return;
    }
    if (categories.custom_categories.length >= MAX_CUSTOM_CATEGORIES) {
      setCategoryError(`You can add at most ${MAX_CUSTOM_CATEGORIES} custom categories.`);
      return;
    }
    setCategoryError(null);
    setNewCategory("");
    onCategoriesChange({
      ...categories,
      custom_categories: [...categories.custom_categories, trimmed],
    });
  };

  const removeCustomCategory = (name: string) => {
    onCategoriesChange({
      ...categories,
      custom_categories: categories.custom_categories.filter((c) => c !== name),
      allowed_categories: categories.allowed_categories.filter((c) => c !== name),
    });
  };

  const toggleAllowedCategory = (name: string) => {
    const has = categories.allowed_categories.includes(name);
    onCategoriesChange({
      ...categories,
      allowed_categories: has
        ? categories.allowed_categories.filter((c) => c !== name)
        : [...categories.allowed_categories, name],
    });
  };

  const togglePermanentCategory = (name: string) => {
    const has = decay.permanent_categories.includes(name);
    onDecayChange({
      ...decay,
      permanent_categories: has
        ? decay.permanent_categories.filter((c) => c !== name)
        : [...decay.permanent_categories, name],
    });
  };

  const allCategoryOptions = Array.from(
    new Set([...DEFAULT_CATEGORY_LABELS, ...categories.custom_categories]),
  );

  return (
    <div className="space-y-4" data-testid="memory-retrieval-panel">
      {/* Memory categories */}
      <section className={cn(CARD, "space-y-4")} aria-labelledby="mem-categories-heading">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h4 id="mem-categories-heading" className="text-sm font-semibold text-ink">
              Memory categories
            </h4>
            <p className="mt-0.5 text-xs text-ink-secondary">
              Organise and filter memories by topic. Turning this off returns all categories normally.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {agentId && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => setSuggestOpen((o) => !o)}
                className={BTN_SECONDARY}
              >
                <Sparkles size={14} aria-hidden="true" />
                Suggest categories
              </button>
            )}
            <label className="flex items-center gap-2 text-xs font-medium text-ink">
              <span>Enabled</span>
              <SwitchPill
                on={categories.enabled}
                disabled={disabled}
                aria-label="Enable memory categories"
                onChange={(checked) => onCategoriesChange({ ...categories, enabled: checked })}
              />
            </label>
          </div>
        </div>

        {suggestOpen && agentId && (
          <div className="space-y-3 rounded-xl border border-primary/25 bg-primary/5 p-3.5 text-xs" data-testid="assist-categories-panel">
            <p className="text-ink-secondary">
              Optional AI-assisted suggestions using your selected writer model once. Preview and pick which categories to add.
            </p>
            <textarea
              aria-label="Business description for category suggestions"
              rows={2}
              disabled={disabled || suggestLoading}
              value={suggestBrief}
              onChange={(e) => setSuggestBrief(e.target.value)}
              placeholder="e.g., Fitness studio helping clients track injury history, class preferences, and nutrition goals."
              className={cn(INPUT, "w-full resize-y text-xs")}
            />
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={disabled || suggestLoading || !suggestBrief.trim()}
                onClick={() => void handleSuggestCategories()}
                className={BTN_SECONDARY}
              >
                {suggestLoading ? "Suggesting..." : "Generate suggestions"}
              </button>
              <button
                type="button"
                onClick={() => { setSuggestOpen(false); setSuggestResult(null); setSuggestError(null); }}
                className="text-ink-secondary hover:text-ink"
              >
                Cancel
              </button>
            </div>
            {suggestError && <p className="text-danger" role="alert">{suggestError}</p>}
            {suggestResult && (
              <div className="space-y-2 rounded-lg border border-border-subtle bg-white p-3">
                {suggestResult.categories.length === 0 ? (
                  <p className="text-ink-muted">No new categories suggested beyond the ones already listed.</p>
                ) : (
                  <>
                    <ul className="space-y-1.5">
                      {suggestResult.categories.map((item) => {
                        const checked = selectedSuggested.includes(item.name);
                        return (
                          <li key={item.name}>
                            <label className="flex items-start gap-2">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={(e) =>
                                  setSelectedSuggested((prev) =>
                                    e.target.checked
                                      ? [...prev, item.name]
                                      : prev.filter((x) => x !== item.name),
                                  )
                                }
                                className="mt-0.5 accent-primary"
                              />
                              <span>
                                <span className="font-mono font-semibold text-ink">{item.name}</span>
                                <span className="block text-ink-secondary">{item.reason}</span>
                              </span>
                            </label>
                          </li>
                        );
                      })}
                    </ul>
                    <button
                      type="button"
                      disabled={selectedSuggested.length === 0}
                      onClick={applySuggestedCategories}
                      className="rounded-lg bg-primary px-3 py-1.5 font-semibold text-white hover:bg-primary/90 disabled:opacity-50"
                    >
                      Add selected categories ({selectedSuggested.length})
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        <div className="grid gap-4 md:grid-cols-2">
          <label className="flex items-start gap-2.5 rounded-xl border border-border-subtle p-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border accent-primary"
              disabled={disabled || !categories.enabled}
              checked={categories.auto_classify}
              onChange={(e) => onCategoriesChange({ ...categories, auto_classify: e.target.checked })}
            />
            <span>
              <span className="block font-medium text-ink">Auto-classify memories</span>
              <span className="text-xs text-ink-secondary">
                Assign one or more matching categories automatically in English, Tanglish, or Tamil.
              </span>
            </span>
          </label>

          <Field
            id="custom-category-input"
            label="Add custom category"
            hint={`Up to ${MAX_CUSTOM_CATEGORIES} custom topics (${categories.custom_categories.length}/${MAX_CUSTOM_CATEGORIES}).`}
          >
            <div className="flex gap-2">
              <input
                id="custom-category-input"
                type="text"
                maxLength={MAX_CATEGORY_LENGTH}
                disabled={disabled || !categories.enabled}
                value={newCategory}
                onChange={(e) => {
                  setNewCategory(e.target.value);
                  if (categoryError) setCategoryError(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addCustomCategory();
                  }
                }}
                placeholder="e.g., astrology_chart"
                className={cn(INPUT, "flex-1")}
              />
              <button
                type="button"
                disabled={disabled || !categories.enabled || !newCategory.trim()}
                onClick={addCustomCategory}
                className={BTN_SECONDARY}
              >
                <Plus size={14} aria-hidden="true" />
                Add
              </button>
            </div>
            {categoryError && <p className="mt-1 text-xs text-danger">{categoryError}</p>}
          </Field>
        </div>

        {categories.custom_categories.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {categories.custom_categories.map((cat) => (
              <span
                key={cat}
                className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-1 text-xs font-medium text-primary"
              >
                {cat}
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => removeCustomCategory(cat)}
                  aria-label={`Remove custom category ${cat}`}
                  className="rounded-full p-0.5 hover:bg-primary/20"
                >
                  <X size={12} aria-hidden="true" />
                </button>
              </span>
            ))}
          </div>
        )}

        <div className="space-y-1.5">
          <p className="text-xs font-medium text-ink-secondary">
            Limit retrieval to specific categories (leave all unchecked to allow every category)
          </p>
          <div className="flex flex-wrap gap-2">
            {allCategoryOptions.map((cat) => {
              const selected = categories.allowed_categories.includes(cat);
              return (
                <button
                  key={cat}
                  type="button"
                  disabled={disabled || !categories.enabled}
                  aria-pressed={selected}
                  onClick={() => toggleAllowedCategory(cat)}
                  className={cn(
                    "rounded-lg border px-2.5 py-1 text-xs font-medium capitalize transition-colors disabled:opacity-50",
                    selected
                      ? "border-primary bg-primary/10 text-primary"
                      : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
                  )}
                >
                  {cat.replace(/_/g, " ")}
                </button>
              );
            })}
          </div>
        </div>
      </section>

      {/* Retrieval */}
      <section className={cn(CARD, "space-y-4")} aria-labelledby="mem-retrieval-heading">
        <div>
          <h4 id="mem-retrieval-heading" className="text-sm font-semibold text-ink">
            Retrieval
          </h4>
          <p className="mt-0.5 text-xs text-ink-secondary">
            Control how matching memories are found, ranked, and attached before each reply. No extra AI calls are added by default.
          </p>
        </div>

        <div className="grid gap-4 md:grid-cols-2">
          <Field
            id="retrieval-min-relevance"
            label="Minimum similarity"
            hint="0.00 keeps all candidates; higher values filter weak matches."
          >
            <input
              id="retrieval-min-relevance"
              type="number"
              min={0}
              max={1}
              step={0.05}
              disabled={disabled}
              value={retrieval.min_relevance}
              onChange={(e) =>
                onRetrievalChange({
                  ...retrieval,
                  min_relevance: Math.min(1, Math.max(0, Number(e.target.value) || 0)),
                })
              }
              className={INPUT}
            />
          </Field>

          <Field
            id="retrieval-max-results"
            label="Maximum matching memories (top K)"
            hint="Between 1 and 50 memories returned per reply (default 8)."
          >
            <input
              id="retrieval-max-results"
              type="number"
              min={1}
              max={50}
              step={1}
              disabled={disabled}
              value={retrieval.max_results}
              onChange={(e) =>
                onRetrievalChange({
                  ...retrieval,
                  max_results: Math.min(50, Math.max(1, Math.round(Number(e.target.value) || 8))),
                })
              }
              className={INPUT}
            />
          </Field>

          <Field
            id="retrieval-semantic-weight"
            label={`Semantic vs keyword weight (${Math.round(retrieval.hybrid_semantic_weight * 100)}% semantic)`}
            hint="Used when hybrid search is turned on."
          >
            <input
              id="retrieval-semantic-weight"
              type="range"
              min={0}
              max={1}
              step={0.05}
              disabled={disabled || !retrieval.hybrid_enabled}
              value={retrieval.hybrid_semantic_weight}
              onChange={(e) =>
                onRetrievalChange({
                  ...retrieval,
                  hybrid_semantic_weight: Number(e.target.value),
                })
              }
              className="w-full accent-primary disabled:opacity-40"
            />
          </Field>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <label className="flex items-start gap-2.5 rounded-xl border border-border-subtle p-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border accent-primary"
              disabled={disabled}
              checked={retrieval.hybrid_enabled}
              onChange={(e) => onRetrievalChange({ ...retrieval, hybrid_enabled: e.target.checked })}
            />
            <span>
              <span className="block font-medium text-ink">Hybrid search</span>
              <span className="text-xs text-ink-secondary">Combine keyword and meaning matches.</span>
            </span>
          </label>

          <label className="flex items-start gap-2.5 rounded-xl border border-border-subtle p-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border accent-primary"
              disabled={disabled}
              checked={retrieval.rerank_enabled}
              onChange={(e) => onRetrievalChange({ ...retrieval, rerank_enabled: e.target.checked })}
            />
            <span>
              <span className="block font-medium text-ink">Rerank matches</span>
              <span className="text-xs text-ink-secondary">Reorder candidates deterministically for relevance to the current message.</span>
            </span>
          </label>

          <label className="flex items-start gap-2.5 rounded-xl border border-border-subtle p-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border accent-primary"
              disabled={disabled}
              checked={retrieval.cross_language_enabled}
              onChange={(e) => onRetrievalChange({ ...retrieval, cross_language_enabled: e.target.checked })}
            />
            <span>
              <span className="block font-medium text-ink">Cross-language matching</span>
              <span className="text-xs text-ink-secondary">Bridge Tamil, Tanglish, and English concepts during search.</span>
            </span>
          </label>

          <label className="flex items-start gap-2.5 rounded-xl border border-border-subtle p-3 text-sm">
            <input
              type="checkbox"
              className="mt-0.5 h-4 w-4 rounded border-border accent-primary"
              disabled={disabled}
              checked={retrieval.latest_valid_only}
              onChange={(e) => onRetrievalChange({ ...retrieval, latest_valid_only: e.target.checked })}
            />
            <span>
              <span className="block font-medium text-ink">Only return current facts</span>
              <span className="text-xs text-ink-secondary">Exclude superseded or outdated memories from reply context.</span>
            </span>
          </label>
        </div>
      </section>

      {/* Memory decay */}
      <section className={cn(CARD, "space-y-4")} aria-labelledby="mem-decay-heading">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h4 id="mem-decay-heading" className="text-sm font-semibold text-ink">
              Recency &amp; ranking decay
            </h4>
            <p className="mt-0.5 text-xs text-ink-secondary">
              Adjusts search ranking order only — it never deletes memories or changes hard retention limits.
            </p>
          </div>
          <label className="flex items-center gap-2 text-xs font-medium text-ink">
            <span>Enabled</span>
            <SwitchPill
              on={decay.enabled}
              disabled={disabled}
              aria-label="Enable ranking decay"
              onChange={(checked) => onDecayChange({ ...decay, enabled: checked })}
            />
          </label>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field id="decay-half-life" label="Half-life (days)" hint="1 to 3,650 days.">
            <input
              id="decay-half-life"
              type="number"
              min={1}
              max={3650}
              disabled={disabled || !decay.enabled}
              value={decay.half_life_days}
              onChange={(e) =>
                onDecayChange({
                  ...decay,
                  half_life_days: Math.min(3650, Math.max(1, Number(e.target.value) || 90)),
                })
              }
              className={INPUT}
            />
          </Field>

          <Field id="decay-recency-boost" label="Recency boost" hint="0.00 to 1.00.">
            <input
              id="decay-recency-boost"
              type="number"
              min={0}
              max={1}
              step={0.05}
              disabled={disabled || !decay.enabled}
              value={decay.recency_boost}
              onChange={(e) =>
                onDecayChange({
                  ...decay,
                  recency_boost: Math.min(1, Math.max(0, Number(e.target.value) || 0)),
                })
              }
              className={INPUT}
            />
          </Field>

          <Field id="decay-frequency-boost" label="Access frequency boost" hint="0.00 to 1.00.">
            <input
              id="decay-frequency-boost"
              type="number"
              min={0}
              max={1}
              step={0.05}
              disabled={disabled || !decay.enabled}
              value={decay.frequency_boost}
              onChange={(e) =>
                onDecayChange({
                  ...decay,
                  frequency_boost: Math.min(1, Math.max(0, Number(e.target.value) || 0)),
                })
              }
              className={INPUT}
            />
          </Field>

          <Field id="decay-floor" label="Minimum decay floor" hint="0.05 to 1.00.">
            <input
              id="decay-floor"
              type="number"
              min={0.05}
              max={1}
              step={0.05}
              disabled={disabled || !decay.enabled}
              value={decay.min_decay_floor}
              onChange={(e) =>
                onDecayChange({
                  ...decay,
                  min_decay_floor: Math.min(1, Math.max(0.05, Number(e.target.value) || 0.25)),
                })
              }
              className={INPUT}
            />
          </Field>
        </div>

        <div className="space-y-1.5">
          <p className="text-xs font-medium text-ink-secondary">
            Protected categories (never faded by decay)
          </p>
          <div className="flex flex-wrap gap-2">
            {allCategoryOptions.map((cat) => {
              const protectedCat = decay.permanent_categories.includes(cat);
              return (
                <button
                  key={cat}
                  type="button"
                  disabled={disabled || !decay.enabled}
                  aria-pressed={protectedCat}
                  onClick={() => togglePermanentCategory(cat)}
                  className={cn(
                    "rounded-lg border px-2.5 py-1 text-xs font-medium capitalize transition-colors disabled:opacity-50",
                    protectedCat
                      ? "border-primary bg-primary/10 text-primary"
                      : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
                  )}
                >
                  {cat.replace(/_/g, " ")}
                </button>
              );
            })}
          </div>
        </div>
      </section>

      {/* Locked Phase 5 notice (honest gating) */}
      <div
        className="flex items-start gap-2.5 rounded-xl border border-border-subtle bg-surface-mid/40 px-4 py-3 text-xs text-ink-secondary"
        data-testid="phase5-locked-notice"
      >
        <Lock size={14} className="mt-0.5 shrink-0 text-ink-muted" aria-hidden="true" />
        <span>
          <strong className="font-semibold text-ink">Relationship graph &amp; automatic profiles are locked.</strong>{" "}
          These optional features unlock only after live memory accuracy passes verification at 100% and approval is granted.
        </span>
      </div>
    </div>
  );
}
