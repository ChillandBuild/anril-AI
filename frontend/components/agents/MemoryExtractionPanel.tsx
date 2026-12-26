"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { AlertTriangle, ExternalLink, Eye, History, Plus, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  MAX_EXAMPLE_CLAUSE_CHARS,
  MAX_EXAMPLE_INPUT_CHARS,
  MAX_EXTRACTION_EXAMPLES,
  MAX_EXTRACTION_INSTRUCTION_CHARS,
  MAX_EXTRACTION_RULE_CHARS,
  MAX_EXTRACTION_RULES,
  MAX_MANUAL_EXTRACTION_CHARS,
  agentConfigApi,
  findExtractionValidationError,
  findSecretViolation,
  type AssistInstructionsResponse,
  type ExtractionDetailLevel,
  type ExtractionExample,
  type ExtractionMode,
  type ExtractionPreviewResponse,
  type MemoryExtractionConfig,
} from "@/lib/agentConfigApi";
import { BTN_ROW_DANGER, BTN_SECONDARY, CARD, Field, INPUT } from "@/components/agents/ui";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { SwitchPill, TickMark } from "@/components/ui/controls";

export const EXTRACTION_LANGUAGE_OPTIONS = [
  { code: "ta", label: "Tamil", tag: "ta" },
  { code: "ta-en", label: "Tanglish", tag: "ta-en" },
  { code: "en", label: "English", tag: "en" },
] as const;

const MODE_OPTIONS: { value: ExtractionMode; label: string }[] = [
  { value: "guided", label: "Guided" },
  { value: "manual", label: "Manual" },
];

const DETAIL_OPTIONS: { value: ExtractionDetailLevel; label: string }[] = [
  { value: "concise", label: "Concise" },
  { value: "balanced", label: "Balanced" },
  { value: "detailed", label: "Detailed" },
];

const DETAIL_HINTS: Record<ExtractionDetailLevel, string> = {
  concise: "Short, atomic facts without extra commentary.",
  balanced: "Clear, self-contained facts with essential context.",
  detailed: "Captures helpful nuances, qualifiers, dates, and context.",
};

/** Pure draft helpers exported for direct unit testing and reuse. */

export function switchExtractionMode(
  config: MemoryExtractionConfig,
  mode: ExtractionMode,
): MemoryExtractionConfig {
  return { ...config, mode };
}

export function addExtractionRule(rules: string[], rawRule: string): string[] {
  const trimmed = rawRule.trim();
  if (!trimmed || rules.length >= MAX_EXTRACTION_RULES || trimmed.length > MAX_EXTRACTION_RULE_CHARS) {
    return rules;
  }
  if (rules.includes(trimmed)) return rules;
  return [...rules, trimmed];
}

export function removeExtractionRule(rules: string[], index: number): string[] {
  return rules.filter((_, i) => i !== index);
}

export function toggleExtractionLanguage(languages: string[], code: string): string[] {
  if (languages.includes(code)) {
    return languages.filter((item) => item !== code);
  }
  return [...languages, code];
}

export function addExtractionExample(examples: ExtractionExample[]): ExtractionExample[] {
  if (examples.length >= MAX_EXTRACTION_EXAMPLES) return examples;
  return [...examples, { input: "", remember: "", ignore: "" }];
}

export function updateExtractionExample(
  examples: ExtractionExample[],
  index: number,
  patch: Partial<ExtractionExample>,
): ExtractionExample[] {
  return examples.map((ex, i) => (i === index ? { ...ex, ...patch } : ex));
}

export function removeExtractionExample(examples: ExtractionExample[], index: number): ExtractionExample[] {
  return examples.filter((_, i) => i !== index);
}

export function playgroundHrefForAgent(agentId: string): string {
  return `/dashboard/agents/playground?agent=${encodeURIComponent(agentId)}`;
}

export interface ExtractionPreviewState {
  loading: boolean;
  result: ExtractionPreviewResponse | null;
  error: string | null;
  stale: boolean;
}

export const INITIAL_EXTRACTION_PREVIEW_STATE: ExtractionPreviewState = {
  loading: false,
  result: null,
  error: null,
  stale: false,
};

/** Runs the read-only extraction preview endpoint with local validation and secret checks. */
export async function executeExtractionPreview(params: {
  agentId: string;
  value: MemoryExtractionConfig;
  currentResult: ExtractionPreviewResponse | null;
  fetcher?: (agentId: string, extraction: MemoryExtractionConfig) => Promise<ExtractionPreviewResponse>;
  onState: (state: ExtractionPreviewState) => void;
}): Promise<void> {
  const { agentId, value, currentResult, fetcher = agentConfigApi.previewExtraction, onState } = params;
  const localError = findExtractionValidationError(value);
  if (localError) {
    onState({ loading: false, result: currentResult, error: localError, stale: false });
    return;
  }
  const secretError = findSecretViolation(value);
  if (secretError) {
    onState({ loading: false, result: currentResult, error: secretError, stale: false });
    return;
  }
  onState({ loading: true, result: currentResult, error: null, stale: false });
  try {
    const result = await fetcher(agentId, value);
    onState({ loading: false, result, error: null, stale: false });
  } catch (err) {
    onState({
      loading: false,
      result: currentResult,
      error: err instanceof Error ? err.message : "Could not load the effective instruction preview.",
      stale: false,
    });
  }
}

export interface MemoryExtractionPanelProps {
  agentId: string;
  value: MemoryExtractionConfig;
  weeklyTidyEnabled: boolean;
  writerModelId?: string | null;
  hasUnsavedChanges?: boolean;
  disabled?: boolean;
  onChange: (next: MemoryExtractionConfig) => void;
  onWeeklyTidyChange: (enabled: boolean) => void;
  onPreview?: (agentId: string, extraction: MemoryExtractionConfig) => Promise<ExtractionPreviewResponse>;
}

const TEXTAREA = cn(INPUT, "min-h-[84px] resize-y");

/**
 * Memory extraction rules, multilingual preferences, weekly tidy-up toggle, and live instruction preview
 * for one character. Guided and manual drafts stay intact when switching modes.
 */
export function MemoryExtractionPanel({
  agentId,
  value,
  weeklyTidyEnabled,
  writerModelId,
  hasUnsavedChanges = false,
  disabled = false,
  onChange,
  onWeeklyTidyChange,
  onPreview,
}: MemoryExtractionPanelProps) {
  const [previewState, setPreviewState] = useState<ExtractionPreviewState>(INITIAL_EXTRACTION_PREVIEW_STATE);
  const [assistOpen, setAssistOpen] = useState(false);
  const [assistBrief, setAssistBrief] = useState("");
  const [assistLoading, setAssistLoading] = useState(false);
  const [assistError, setAssistError] = useState<string | null>(null);
  const [assistResult, setAssistResult] = useState<AssistInstructionsResponse | null>(null);

  const handleSuggestInstructions = async () => {
    setAssistError(null);
    setAssistResult(null);
    if (!assistBrief.trim()) {
      setAssistError("Describe what this assistant helps customers with first.");
      return;
    }
    setAssistLoading(true);
    try {
      const res = await agentConfigApi.suggestInstructions(agentId, {
        business_brief: assistBrief.trim(),
        languages: value.languages.length ? value.languages : ["en"],
        detail_level: value.detail_level,
        writer_model_id: writerModelId ?? null,
        existing_draft: value,
      });
      setAssistResult(res);
    } catch (err) {
      setAssistError(err instanceof Error ? err.message : "Could not generate suggestions.");
    } finally {
      setAssistLoading(false);
    }
  };

  const applySuggestion = () => {
    if (!assistResult) return;
    onChange({ ...value, ...assistResult.suggestion, mode: "guided" });
    setAssistResult(null);
    setAssistOpen(false);
  };

  const serializedDraft = JSON.stringify(value);
  useEffect(() => {
    setPreviewState((prev) => (prev.result !== null && !prev.stale ? { ...prev, stale: true } : prev));
  }, [serializedDraft]);

  const update = (patch: Partial<MemoryExtractionConfig>) => {
    onChange({ ...value, ...patch });
  };

  const validationError = findExtractionValidationError(value);
  const knownLanguageCodes = new Set<string>(EXTRACTION_LANGUAGE_OPTIONS.map((o) => o.code));
  const extraLanguages = value.languages.filter((code) => !knownLanguageCodes.has(code));

  const handlePreview = () =>
    executeExtractionPreview({
      agentId,
      value,
      currentResult: previewState.result,
      fetcher: onPreview,
      onState: setPreviewState,
    });

  return (
    <div className={cn(CARD, "space-y-5")} data-testid="memory-extraction-panel">
      {/* Header & Playground CTA */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border-subtle pb-4">
        <div className="min-w-0 flex-1">
          <h4 className="text-sm font-semibold text-ink">Memory extraction &amp; tidy-up</h4>
          <p className="mt-0.5 text-xs text-ink-secondary">
            Shape what Anril remembers from conversations and choose whether weekly memory tidy-up runs.
          </p>
        </div>
        <div className="flex flex-col items-start gap-1 sm:items-end">
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={disabled}
              onClick={() => setAssistOpen((o) => !o)}
              className={BTN_SECONDARY}
            >
              <Sparkles size={14} aria-hidden="true" />
              Suggest rules
            </button>
            <Link href={playgroundHrefForAgent(agentId)} className={BTN_SECONDARY}>
              <ExternalLink size={14} aria-hidden="true" />
              Test draft instructions in Playground
            </Link>
          </div>
          {hasUnsavedChanges && (
            <p className="text-[11px] text-amber-800">
              Unsaved changes — save AI settings before testing in Playground.
            </p>
          )}
        </div>
      </div>

      {/* Optional AI-assisted custom instruction generator (preview + explicit approval only) */}
      {assistOpen && (
        <div className="space-y-3 rounded-xl border border-primary/25 bg-primary/5 p-4" data-testid="assist-instructions-panel">
          <div>
            <h5 className="text-xs font-semibold text-ink">AI-assisted instruction draft (optional)</h5>
            <p className="mt-0.5 text-[11px] text-ink-secondary">
              Uses your selected memory writer model once when you click Generate. Nothing is applied until you preview and approve it.
            </p>
          </div>
          <textarea
            aria-label="Describe your business or assistant"
            rows={2}
            disabled={disabled || assistLoading}
            value={assistBrief}
            onChange={(e) => setAssistBrief(e.target.value)}
            placeholder="e.g., A Tamil/English clinic receptionist that schedules appointments and remembers allergies and preferred doctor."
            className={cn(INPUT, "w-full resize-y text-xs")}
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={disabled || assistLoading || !assistBrief.trim()}
              onClick={() => void handleSuggestInstructions()}
              className={BTN_SECONDARY}
            >
              {assistLoading ? "Generating..." : "Generate preview"}
            </button>
            <button
              type="button"
              onClick={() => { setAssistOpen(false); setAssistResult(null); setAssistError(null); }}
              className="text-xs text-ink-secondary hover:text-ink"
            >
              Cancel
            </button>
          </div>
          {assistError && <p className="text-xs text-danger" role="alert">{assistError}</p>}
          {assistResult && (
            <div className="space-y-2 rounded-lg border border-border-subtle bg-white p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-muted">
                <span>Model: {assistResult.model_used}</span>
                <span>
                  {assistResult.usage.latency_ms != null ? `${assistResult.usage.latency_ms} ms` : ""}
                  {assistResult.usage.input_tokens != null ? ` · ${assistResult.usage.input_tokens} in / ${assistResult.usage.output_tokens ?? 0} out tokens` : ""}
                </span>
              </div>
              <p><strong>Customer instructions:</strong> {assistResult.suggestion.customer_instructions || "—"}</p>
              <p><strong>Assistant instructions:</strong> {assistResult.suggestion.assistant_instructions || "—"}</p>
              {assistResult.suggestion.remember_rules.length > 0 && (
                <p><strong>Remember:</strong> {assistResult.suggestion.remember_rules.join("; ")}</p>
              )}
              {assistResult.suggestion.ignore_rules.length > 0 && (
                <p><strong>Ignore:</strong> {assistResult.suggestion.ignore_rules.join("; ")}</p>
              )}
              <p className="text-[11px] text-ink-muted">{assistResult.note}</p>
              <div className="flex gap-2 pt-1">
                <button
                  type="button"
                  onClick={applySuggestion}
                  className="rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-white hover:bg-primary/90"
                >
                  Apply to draft
                </button>
                <button
                  type="button"
                  onClick={() => setAssistResult(null)}
                  className={BTN_SECONDARY}
                >
                  Discard
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Guided vs Manual toggle */}
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label id="extraction-mode-label" className="text-sm font-medium text-ink">
            Instruction mode
          </label>
          <SegmentedControl
            id="extraction-mode"
            aria-labelledby="extraction-mode-label"
            value={value.mode}
            disabled={disabled}
            onChange={(nextMode) => onChange(switchExtractionMode(value, nextMode))}
            options={MODE_OPTIONS}
          />
        </div>
        <p className="text-xs text-ink-secondary">
          {value.mode === "guided"
            ? "Use structured rules, languages, and examples. Your manual draft stays saved if you switch."
            : "Write full extraction instructions yourself. Your guided rules stay saved in draft if you switch back."}
        </p>
      </div>

      {/* Guided mode fields */}
      {value.mode === "guided" ? (
        <div className="space-y-5">
          <div className="grid gap-4 md:grid-cols-2">
            <Field
              id="extraction-customer-instructions"
              label="Customer extraction instructions"
              hint={`What to capture from customer messages (${value.customer_instructions.length}/${MAX_EXTRACTION_INSTRUCTION_CHARS}).`}
            >
              <textarea
                id="extraction-customer-instructions"
                disabled={disabled}
                maxLength={MAX_EXTRACTION_INSTRUCTION_CHARS}
                value={value.customer_instructions}
                onChange={(e) => update({ customer_instructions: e.target.value })}
                placeholder="e.g., Remember dietary preferences, family members, and upcoming events."
                className={TEXTAREA}
              />
            </Field>

            <Field
              id="extraction-assistant-instructions"
              label="Assistant extraction instructions"
              hint={`What to capture from assistant replies (${value.assistant_instructions.length}/${MAX_EXTRACTION_INSTRUCTION_CHARS}).`}
            >
              <textarea
                id="extraction-assistant-instructions"
                disabled={disabled}
                maxLength={MAX_EXTRACTION_INSTRUCTION_CHARS}
                value={value.assistant_instructions}
                onChange={(e) => update({ assistant_instructions: e.target.value })}
                placeholder="e.g., Record promised follow-ups or scheduled callback windows."
                className={TEXTAREA}
              />
            </Field>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <RuleListEditor
              idPrefix="remember-rules"
              label="Remember rules"
              hint="Specific facts to always store when mentioned."
              placeholder="e.g., Preferred appointment time"
              rules={value.remember_rules}
              disabled={disabled}
              onChange={(remember_rules) => update({ remember_rules })}
            />
            <RuleListEditor
              idPrefix="ignore-rules"
              label="Ignore rules"
              hint="Details to skip and never store as long-term memories."
              placeholder="e.g., One-off OTP or delivery codes"
              rules={value.ignore_rules}
              disabled={disabled}
              onChange={(ignore_rules) => update({ ignore_rules })}
            />
          </div>

          {/* Multilingual & Detail level */}
          <div className="grid gap-4 border-t border-border-subtle pt-4 md:grid-cols-2">
            <div className="space-y-2.5">
              <div>
                <p className="text-sm font-medium text-ink">Conversation languages</p>
                <p className="text-xs text-ink-secondary">
                  Select the languages your customers write in so facts are understood accurately.
                </p>
              </div>
              <div className="flex flex-wrap gap-2" role="group" aria-label="Conversation languages">
                {EXTRACTION_LANGUAGE_OPTIONS.map((lang) => {
                  const active = value.languages.includes(lang.code);
                  return (
                    <button
                      key={lang.code}
                      type="button"
                      role="checkbox"
                      aria-checked={active}
                      disabled={disabled}
                      onClick={() => update({ languages: toggleExtractionLanguage(value.languages, lang.code) })}
                      className={cn(
                        "inline-flex items-center gap-2 rounded-xl border px-3 py-1.5 text-xs font-medium transition-colors",
                        active
                          ? "border-primary/40 bg-primary-50 text-ink"
                          : "border-border bg-white text-ink-secondary hover:border-primary/30 hover:text-ink",
                        disabled && "cursor-not-allowed opacity-50",
                      )}
                    >
                      <TickMark checked={active} size="sm" disabled={disabled} />
                      <span>{lang.label}</span>
                      <span className="font-mono text-[11px] text-ink-muted">{lang.tag}</span>
                    </button>
                  );
                })}
                {extraLanguages.map((code) => (
                  <button
                    key={code}
                    type="button"
                    role="checkbox"
                    aria-checked
                    disabled={disabled}
                    onClick={() => update({ languages: toggleExtractionLanguage(value.languages, code) })}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-primary/40 bg-primary-50 px-3 py-1.5 text-xs font-medium text-ink"
                  >
                    <TickMark checked size="sm" disabled={disabled} />
                    <span>{code}</span>
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-3">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-ink">Preserve original language</p>
                  <p className="text-xs text-ink-secondary">
                    Keep key terms in the customer&apos;s own language instead of translating everything.
                  </p>
                </div>
                <SwitchPill
                  on={value.preserve_original_language}
                  disabled={disabled}
                  onChange={(next) => update({ preserve_original_language: next })}
                  aria-label="Preserve original language"
                />
              </div>

              <div className="space-y-1.5">
                <label id="extraction-detail-level-label" className="block text-sm font-medium text-ink">
                  Memory detail level
                </label>
                <SegmentedControl
                  id="extraction-detail-level"
                  aria-labelledby="extraction-detail-level-label"
                  value={value.detail_level}
                  disabled={disabled}
                  onChange={(detail_level) => update({ detail_level })}
                  options={DETAIL_OPTIONS}
                />
                <p className="text-xs text-ink-secondary">{DETAIL_HINTS[value.detail_level]}</p>
              </div>
            </div>
          </div>

          {/* Extraction examples */}
          <div className="space-y-3 border-t border-border-subtle pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p className="text-sm font-medium text-ink">
                  Extraction examples ({value.examples.length}/{MAX_EXTRACTION_EXAMPLES})
                </p>
                <p className="text-xs text-ink-secondary">
                  Show sample messages with what to remember and what to ignore.
                </p>
              </div>
              <button
                type="button"
                disabled={disabled || value.examples.length >= MAX_EXTRACTION_EXAMPLES}
                onClick={() => update({ examples: addExtractionExample(value.examples) })}
                className={BTN_SECONDARY}
              >
                <Plus size={14} aria-hidden="true" />
                Add example
              </button>
            </div>

            {value.examples.length === 0 ? (
              <p className="rounded-xl border border-dashed border-border px-3 py-2.5 text-xs text-ink-muted">
                No examples added yet. Add up to {MAX_EXTRACTION_EXAMPLES} examples to teach edge cases.
              </p>
            ) : (
              <div className="space-y-3">
                {value.examples.map((ex, idx) => {
                  const needsInput = !ex.input.trim();
                  const needsGuidance = !ex.remember.trim() && !ex.ignore.trim();
                  return (
                    <div
                      key={idx}
                      data-example-index={idx}
                      className="space-y-3 rounded-xl border border-border-subtle bg-surface-mid/30 p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-ink">Example {idx + 1}</span>
                        <button
                          type="button"
                          disabled={disabled}
                          aria-label={`Remove example ${idx + 1}`}
                          onClick={() => update({ examples: removeExtractionExample(value.examples, idx) })}
                          className={BTN_ROW_DANGER}
                        >
                          <Trash2 size={13} aria-hidden="true" />
                          Remove
                        </button>
                      </div>
                      <Field id={`example-input-${idx}`} label="Sample message">
                        <input
                          id={`example-input-${idx}`}
                          type="text"
                          disabled={disabled}
                          maxLength={MAX_EXAMPLE_INPUT_CHARS}
                          value={ex.input}
                          onChange={(e) =>
                            update({
                              examples: updateExtractionExample(value.examples, idx, { input: e.target.value }),
                            })
                          }
                          placeholder="e.g., Enaku Friday morning slot venum, aana ippo travel la iruken."
                          className={INPUT}
                        />
                      </Field>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <Field id={`example-remember-${idx}`} label="Remember">
                          <input
                            id={`example-remember-${idx}`}
                            type="text"
                            disabled={disabled}
                            maxLength={MAX_EXAMPLE_CLAUSE_CHARS}
                            value={ex.remember}
                            onChange={(e) =>
                              update({
                                examples: updateExtractionExample(value.examples, idx, {
                                  remember: e.target.value,
                                }),
                              })
                            }
                            placeholder="e.g., Prefers Friday morning appointments."
                            className={INPUT}
                          />
                        </Field>
                        <Field id={`example-ignore-${idx}`} label="Ignore">
                          <input
                            id={`example-ignore-${idx}`}
                            type="text"
                            disabled={disabled}
                            maxLength={MAX_EXAMPLE_CLAUSE_CHARS}
                            value={ex.ignore}
                            onChange={(e) =>
                              update({
                                examples: updateExtractionExample(value.examples, idx, {
                                  ignore: e.target.value,
                                }),
                              })
                            }
                            placeholder="e.g., Currently travelling today."
                            className={INPUT}
                          />
                        </Field>
                      </div>
                      {(needsInput || needsGuidance) && (
                        <p className="text-xs text-danger">
                          Enter a sample message and at least one Remember or Ignore note.
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      ) : (
        /* Manual mode */
        <div className="space-y-3">
          <Field
            id="extraction-manual-instructions"
            label="Manual extraction instructions"
            hint={`Full extraction prompt (${value.manual_instructions.length}/${MAX_MANUAL_EXTRACTION_CHARS} characters).`}
          >
            <textarea
              id="extraction-manual-instructions"
              disabled={disabled}
              maxLength={MAX_MANUAL_EXTRACTION_CHARS}
              value={value.manual_instructions}
              onChange={(e) => update({ manual_instructions: e.target.value })}
              placeholder="Write custom memory extraction instructions for this character..."
              className={cn(INPUT, "min-h-[140px] resize-y font-mono text-xs")}
            />
          </Field>
        </div>
      )}

      {/* Weekly memory tidy-up toggle */}
      <div className="flex items-start justify-between gap-4 border-t border-border-subtle pt-4">
        <div>
          <p className="text-sm font-medium text-ink">Weekly memory tidy-up</p>
          <p className="text-xs text-ink-secondary">
            {weeklyTidyEnabled
              ? "On — Once a week, Anril merges duplicate facts and clears outdated ones so memory stays sharp."
              : "Off — Weekly tidy-up is paused. Existing memories stay untouched and are not merged or removed automatically."}
          </p>
        </div>
        <SwitchPill
          on={weeklyTidyEnabled}
          disabled={disabled}
          onChange={onWeeklyTidyChange}
          aria-label="Toggle weekly memory tidy-up"
        />
      </div>

      {/* Effective instruction preview */}
      <ExtractionPreviewBox
        state={previewState}
        validationError={validationError}
        disabled={disabled}
        onPreview={() => void handlePreview()}
      />

      {/* Instruction history & restoration note */}
      <div className="flex items-start gap-2 rounded-xl border border-border-subtle bg-surface-mid/40 px-3.5 py-2.5 text-xs text-ink-secondary">
        <History size={14} className="mt-0.5 shrink-0 text-ink-muted" aria-hidden="true" />
        <p>
          Saved extraction rules and tidy-up changes appear in{" "}
          <a href="#settings-history" className="font-medium text-primary underline underline-offset-2">
            Settings history
          </a>{" "}
          below, where you can review past versions and restore an earlier setup.
        </p>
      </div>
    </div>
  );
}

export function ExtractionPreviewBox({
  state,
  validationError,
  disabled = false,
  onPreview,
}: {
  state: ExtractionPreviewState;
  validationError?: string | null;
  disabled?: boolean;
  onPreview: () => void;
}) {
  const { loading, result, error, stale } = state;
  return (
    <div className="space-y-3 border-t border-border-subtle pt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-sm font-medium text-ink">Effective instruction preview</p>
          <p className="text-xs text-ink-secondary">
            See the exact instructions Anril builds from your draft before saving.
          </p>
        </div>
        <button
          type="button"
          disabled={disabled || loading}
          aria-busy={loading || undefined}
          onClick={onPreview}
          className={BTN_SECONDARY}
        >
          {loading ? (
            <RefreshCw size={14} className="animate-spin" aria-hidden="true" />
          ) : (
            <Eye size={14} aria-hidden="true" />
          )}
          {loading ? "Loading preview…" : result ? "Refresh preview" : "Preview effective instructions"}
        </button>
      </div>

      {validationError && !error && (
        <p role="alert" className="text-xs text-danger">
          {validationError}
        </p>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-danger/20 bg-danger/5 px-3 py-2.5 text-xs text-danger">
          {error}
        </div>
      )}

      {result && (
        <div className="space-y-2 rounded-xl border border-border-subtle bg-surface-mid/40 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-ink">Compiled instructions</span>
            <div className="flex items-center gap-2">
              {stale && <span className="text-amber-700">Draft changed — refresh to update</span>}
              <span className="rounded-full bg-white px-2 py-0.5 font-mono text-[11px] text-ink-secondary">
                {result.char_count} characters
              </span>
            </div>
          </div>

          {result.warnings.length > 0 && (
            <ul className="space-y-1 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
              {result.warnings.map((warning) => (
                <li key={warning} className="flex items-start gap-1.5">
                  <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
                  <span>{warning}</span>
                </li>
              ))}
            </ul>
          )}

          {result.effective_instructions ? (
            <pre className="max-h-60 overflow-auto whitespace-pre-wrap rounded-lg border border-border-subtle bg-white p-3 font-mono text-xs text-ink">
              {result.effective_instructions}
            </pre>
          ) : (
            <p className="text-xs text-ink-secondary">
              No custom instructions are active yet — balanced extraction runs automatically.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function RuleListEditor({
  idPrefix,
  label,
  hint,
  placeholder,
  rules,
  disabled,
  onChange,
}: {
  idPrefix: string;
  label: string;
  hint: string;
  placeholder: string;
  rules: string[];
  disabled: boolean;
  onChange: (next: string[]) => void;
}) {
  const [draftRule, setDraftRule] = useState("");
  const atLimit = rules.length >= MAX_EXTRACTION_RULES;

  const commitRule = () => {
    const next = addExtractionRule(rules, draftRule);
    if (next !== rules) {
      onChange(next);
      setDraftRule("");
    }
  };

  return (
    <div className="space-y-2 rounded-xl border border-border-subtle p-3">
      <div className="flex items-center justify-between gap-2">
        <label htmlFor={`${idPrefix}-input`} className="text-xs font-semibold text-ink">
          {label}
        </label>
        <span className="font-mono text-[11px] text-ink-muted">
          {rules.length}/{MAX_EXTRACTION_RULES}
        </span>
      </div>
      <p className="text-xs text-ink-secondary">{hint}</p>

      {rules.length === 0 ? (
        <p className="text-xs text-ink-muted">No rules added yet.</p>
      ) : (
        <ul className="space-y-1.5">
          {rules.map((rule, idx) => (
            <li
              key={`${rule}-${idx}`}
              className="flex items-center justify-between gap-2 rounded-lg border border-border-subtle bg-surface-mid/40 px-2.5 py-1.5 text-xs"
            >
              <span className="min-w-0 flex-1 break-words text-ink">{rule}</span>
              {!disabled && (
                <button
                  type="button"
                  aria-label={`Remove ${label.toLowerCase()} rule: ${rule}`}
                  onClick={() => onChange(removeExtractionRule(rules, idx))}
                  className="shrink-0 rounded p-1 text-danger hover:bg-danger/10"
                >
                  <Trash2 size={13} aria-hidden="true" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {!disabled && (
        <div className="flex items-center gap-2 pt-1">
          <input
            id={`${idPrefix}-input`}
            type="text"
            disabled={atLimit}
            maxLength={MAX_EXTRACTION_RULE_CHARS}
            value={draftRule}
            onChange={(e) => setDraftRule(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                commitRule();
              }
            }}
            placeholder={atLimit ? `Maximum ${MAX_EXTRACTION_RULES} rules reached` : placeholder}
            className={INPUT}
          />
          <button
            type="button"
            disabled={atLimit || !draftRule.trim()}
            onClick={commitRule}
            className={BTN_SECONDARY}
          >
            <Plus size={14} aria-hidden="true" />
            Add
          </button>
        </div>
      )}
    </div>
  );
}
