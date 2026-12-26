"use client";
import { useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  Lock,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
  FIXED_EMBEDDING_DIMS,
  FIXED_EMBEDDING_MODEL,
  MEMORY_CATEGORIES,
  agentConfigApi,
  agentPickerOptions,
  applyPreset,
  buildConsequentialChangeDiff,
  classifyPreset,
  createRefusalMessage,
  deriveCustomerAllowedPolicy,
  detectMissingPrerequisites,
  filterCatalogForPolicy,
  findExtractionValidationError,
  findSecretViolation,
  normalizeMemoryCategories,
  normalizeMemoryDecay,
  normalizeMemoryExtraction,
  normalizeRetrievalConfig,
  parseConflictError,
  patchFromAgentConfig,
  suggestedPresetForLanguage,
  type AgentConfig,
  type CatalogPayload,
  type CustomerAllowedPolicy,
  type EffectiveConfig,
  type ExtractionTimingMode,
  type FilteredModelOption,
  type MemoryCategory,
  type NewAgentEngineId,
  type PresetId,
} from "@/lib/agentConfigApi";
import { createOnce, pickForRefusal, pickerSelectOptions, presetPicks, specialisedWriterMissing, type Picks } from "@/components/agents/createAgent";
import { LANGUAGES, LANGUAGE_LABEL } from "@/components/agents/characterForm";
import { MemoryExtractionPanel } from "@/components/agents/MemoryExtractionPanel";
import { MemoryRetrievalPanel } from "@/components/agents/MemoryRetrievalPanel";
import { ModelComparisonTable } from "@/components/agents/ModelComparisonTable";
import { BTN_PRIMARY, BTN_SECONDARY, CARD, Field, INPUT } from "@/components/agents/ui";
import { Select } from "@/components/ui/Select";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { SwitchPill } from "@/components/ui/controls";

interface AgentConfigPanelProps {
  agentId: string;
  initialConfig: AgentConfig;
  initialEffective: EffectiveConfig;
  allowedPolicy?: CustomerAllowedPolicy | null;
  catalog?: CatalogPayload | null;
  catalogError?: string | null;
  onReload?: () => Promise<void>;
  onSaved?: (config: AgentConfig, effective: EffectiveConfig) => void;
}

const UNAVAILABLE_POLICY_MSG =
  "Could not load your model choices, so changes are paused.";

function modelOptionLabel(m: FilteredModelOption, keyReasons: Map<string, string>): string {
  const reason = m.blocked
    ? "Not available"
    : m.deprecatedByPolicy
      ? "not currently permitted"
      : keyReasons.get(m.model_id);
  return reason ? `${m.display_name} (${reason})` : m.display_name;
}

const TIMING_OPTIONS: { value: ExtractionTimingMode; label: string }[] = [
  { value: "per_exchange", label: "Per exchange" },
  { value: "batch", label: "Batch" },
  { value: "hybrid_batch", label: "Hybrid batch" },
];

const MODE_BADGE: Record<EffectiveConfig["mode"], { label: string; className: string }> = {
  release_b: { label: "Active", className: "bg-success/10 text-success" },
  configuration_required: { label: "Setup needed", className: "bg-danger/10 text-danger" },
  legacy_pinned: { label: "Old memory", className: "bg-surface-mid text-ink-secondary" },
};

/**
 * One agent's AI and memory settings. Example: the owner changes Meera's memory writer and saves.
 * Only what the business is allowed is listed, nothing is picked for them, and a saved model that
 * stopped working is named until they pick another. No keys are ever asked for or shown.
 */
export function AgentConfigPanel({
  agentId,
  initialConfig,
  initialEffective,
  allowedPolicy,
  catalog,
  catalogError,
  onReload,
  onSaved,
}: AgentConfigPanelProps) {
  const [saved, setSaved] = useState<AgentConfig>(initialConfig);
  const [draft, setDraft] = useState<AgentConfig>(initialConfig);
  const [effective, setEffective] = useState<EffectiveConfig>(initialEffective);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [savedBanner, setSavedBanner] = useState(false);
  const [pendingReplyFallback, setPendingReplyFallback] = useState("");
  const [pendingWriterFallback, setPendingWriterFallback] = useState("");
  const [pickErrors, setPickErrors] = useState<Partial<Record<keyof Picks, string>>>({});
  const saveLock = useRef(false);

  const policyMissing =
    !catalog ||
    Boolean(catalogError) ||
    catalog.policy_configured === false ||
    effective.unavailable_reasons.includes("client_policy_missing");

  const policy = useMemo<CustomerAllowedPolicy | null>(() => {
    if (allowedPolicy) return allowedPolicy;
    if (!catalog) return null;
    return deriveCustomerAllowedPolicy(catalog, effective);
  }, [allowedPolicy, catalog, effective]);

  const filtered = useMemo(
    () => (catalog && policy ? filterCatalogForPolicy(catalog, policy, draft) : null),
    [catalog, policy, draft],
  );

  const prerequisites = useMemo(
    () =>
      detectMissingPrerequisites(effective, {
        catalog: catalog ?? null,
        config: draft,
        allowedPolicy: policy,
      }),
    [effective, catalog, draft, policy],
  );

  // The three main pickers: what may be chosen, greyed with the reason when Anril has not set its key.
  const picker = useMemo(
    () => (catalog && policy ? agentPickerOptions(catalog, { allowed: policy, effective }) : null),
    [catalog, policy, effective],
  );
  const keyReasons = new Map(
    [...(picker?.writers ?? []), ...(picker?.replyModels ?? [])].flatMap((o) => (o.reason ? [[o.id, o.reason] as const] : [])),
  );
  const nothingAllowed =
    catalog?.policy_configured === false ||
    Boolean(picker && !catalogError && (!picker.engines.length || !picker.writers.length || !picker.replyModels.length));
  const suggestedId = catalog ? suggestedPresetForLanguage(draft.language, catalog) : null;
  const smallTalkMissing = draft.small_talk_enabled && !draft.small_talk_model_id;
  const splitWriterMissing = specialisedWriterMissing(draft.writer_mode, draft.specialised_writers);
  const extractionDraft = useMemo(
    () => normalizeMemoryExtraction(draft.memory_extraction),
    [draft.memory_extraction],
  );
  const categoriesDraft = useMemo(
    () => normalizeMemoryCategories(draft.memory_categories),
    [draft.memory_categories],
  );
  const retrievalDraft = useMemo(
    () => normalizeRetrievalConfig(draft.retrieval_config),
    [draft.retrieval_config],
  );
  const decayDraft = useMemo(
    () => normalizeMemoryDecay(draft.memory_decay),
    [draft.memory_decay],
  );
  const weeklyTidyEnabled = draft.weekly_tidy_enabled ?? true;
  const extractionValidationError = useMemo(
    () => findExtractionValidationError(extractionDraft),
    [extractionDraft],
  );

  const patch = useMemo(() => patchFromAgentConfig(saved, draft), [saved, draft]);
  const dirty = Object.keys(patch).length > 0;
  const diffs = useMemo(
    () => (dirty && catalog ? buildConsequentialChangeDiff(saved, draft, catalog) : []),
    [dirty, saved, draft, catalog],
  );

  const engineChanged = draft.engine !== saved.engine;
  const hasBlockedModel = prerequisites.some((p) => p.code === "blocked_model");
  const controlsPaused = policyMissing || !catalog || !policy || !filtered;

  const updateDraft = (updater: (prev: AgentConfig) => AgentConfig) => {
    if (!catalog) return;
    setSavedBanner(false);
    setError(null);
    setPickErrors({});
    setDraft((prev) => {
      const next = updater(prev);
      const nextPreset = classifyPreset({
        preset_id: next.preset_id,
        engine: next.engine,
        writer_model_id: next.writer_model_id,
        reply_model_id: next.reply_model_id,
        catalog,
      });
      return next.preset_id === nextPreset ? next : { ...next, preset_id: nextPreset };
    });
  };

  const handlePresetChange = (presetId: PresetId) => {
    if (!catalog || !picker) return;
    setSavedBanner(false);
    setError(null);
    setPickErrors({});
    const preset = catalog.presets.find((p) => p.id === presetId);
    setDraft((prev) => {
      const next = applyPreset(prev, presetId, catalog);
      if (!preset) return next;
      // A greyed model is never filled in: that box keeps what it had.
      const picks = presetPicks(preset, picker, {
        memory_engine_id: prev.engine,
        memory_writer_model_id: prev.writer_model_id ?? "",
        reply_model_id: prev.reply_model_id,
      });
      const filled = {
        ...next,
        writer_model_id: next.writer_mode === "single" ? picks.memory_writer_model_id || null : next.writer_model_id,
        reply_model_id: picks.reply_model_id,
      };
      return { ...filled, preset_id: classifyPreset({ ...filled, catalog }) };
    });
  };

  const handleEngineChange = (engine: NewAgentEngineId) => {
    if (!filtered) return;
    updateDraft((prev) => ({
      ...prev,
      engine,
      writer_mode: "single",
      specialised_writers: null,
      extraction_timing: {
        mode: "per_exchange",
        batch_size: null,
        inactivity_seconds: null,
        max_delay_seconds: null,
      },
    }));
  };

  const handleSave = async () => {
    if (!dirty || controlsPaused || smallTalkMissing || splitWriterMissing || Boolean(extractionValidationError)) return;
    if (engineChanged) {
      setError("Moving a saved agent to another memory engine is done with a migration preview.");
      return;
    }
    const secretErr = findSecretViolation(patch);
    if (secretErr) {
      setError(secretErr);
      return;
    }
    await createOnce(saveLock, async () => {
    setSaving(true);
    setPickErrors({});
    setError(null);
    setConflictMsg(null);
    setSavedBanner(false);
    try {
      const result = await agentConfigApi.updateConfig(agentId, patch, saved.config_version);
      const nextConfig = result.config ?? draft;
      const nextEffective = result.effective;
      setSaved(nextConfig);
      setDraft(nextConfig);
      setEffective(nextEffective);
      setSavedBanner(true);
      onSaved?.(nextConfig, nextEffective);
    } catch (err) {
      const conflict = parseConflictError(err, "agent AI settings");
      const detail = (err as { detail?: unknown }).detail;
      const field = pickForRefusal(detail);
      if (conflict) {
        setConflictMsg(conflict.message);
      } else if (field) {
        setPickErrors({ [field]: createRefusalMessage(detail) });
      } else {
        setError(err instanceof Error ? err.message : "Could not save AI & memory settings.");
      }
    } finally {
      setSaving(false);
    }
    });
  };

  const handleReload = async () => {
    setReloading(true);
    setConflictMsg(null);
    setError(null);
    try {
      if (onReload) {
        await onReload();
      } else {
        const fresh = await agentConfigApi.getConfig(agentId);
        if (fresh.config) {
          setSaved(fresh.config);
          setDraft(fresh.config);
        }
        setEffective(fresh.effective);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reload the latest configuration.");
    } finally {
      setReloading(false);
    }
  };

  const moveFallback = (field: "reply_fallback_chain" | "writer_fallback_chain", index: number, delta: number) => {
    updateDraft((prev) => {
      const list = [...prev[field]];
      const target = index + delta;
      if (target < 0 || target >= list.length) return prev;
      [list[index], list[target]] = [list[target], list[index]];
      return { ...prev, [field]: list };
    });
  };

  const addFallback = (field: "reply_fallback_chain" | "writer_fallback_chain", modelId: string) => {
    if (!modelId) return;
    updateDraft((prev) => {
      if (prev[field].includes(modelId)) return prev;
      return { ...prev, [field]: [...prev[field], modelId] };
    });
    if (field === "reply_fallback_chain") setPendingReplyFallback("");
    else setPendingWriterFallback("");
  };

  const removeFallback = (field: "reply_fallback_chain" | "writer_fallback_chain", modelId: string) => {
    updateDraft((prev) => ({
      ...prev,
      [field]: prev[field].filter((id) => id !== modelId),
    }));
  };

  const displayModelName = (id: string | null | undefined) =>
    catalog?.models.find((m) => m.model_id === id)?.display_name ?? id ?? "—";

  const engineName = (id: string) =>
    (catalog?.engines.find((e) => e.id === id)?.label ?? (id === "mem0_oss" ? "Mem0 Native" : id)).replace("Mem0 OSS", "Mem0");
  const badge = hasBlockedModel
    ? { label: "Blocked model", className: "bg-danger/10 text-danger" }
    : MODE_BADGE[effective.mode];
  const saveDisabled =
    !dirty || saving || engineChanged || smallTalkMissing || splitWriterMissing || Boolean(extractionValidationError);

  if (nothingAllowed) {
    return (
      <p role="status" className={cn(CARD, "text-sm text-ink-secondary")}>
        No models are turned on for your business yet. Ask Anril to turn them on.
      </p>
    );
  }

  if (controlsPaused) {
    return (
      <div className="space-y-4">
        <div role="alert" className={cn(CARD, "space-y-3 border-danger/25 bg-danger/5")}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex items-start gap-2.5">
              <ShieldAlert size={18} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />
              <div>
                <h3 className="text-sm font-semibold text-danger">AI &amp; Memory Settings couldn&apos;t load</h3>
                <p className="mt-0.5 text-xs text-ink">
                  {catalogError || UNAVAILABLE_POLICY_MSG}
                </p>
              </div>
            </div>
            <button type="button" onClick={handleReload} disabled={reloading} className={BTN_SECONDARY}>
              <RefreshCw size={14} className={reloading ? "animate-spin" : ""} aria-hidden="true" />
              {reloading ? "Loading…" : "Try again"}
            </button>
          </div>
          {error && <p className="text-xs text-danger">{error}</p>}
        </div>

        <div className={cn(CARD, "grid gap-2 text-xs sm:grid-cols-4")}>
          <SummaryCell label="Saved engine" value={engineName(saved.engine)} />
          <SummaryCell label="Saved reply model" value={saved.reply_model_id} mono />
          <SummaryCell label="Saved writer" value={saved.writer_model_id ?? saved.writer_mode} mono />
          <SummaryCell
            label="Embedding (fixed)"
            value={`${effective.embedding_model_id ?? FIXED_EMBEDDING_MODEL} · ${effective.embedding_dims ?? FIXED_EMBEDDING_DIMS}d`}
            mono
          />
        </div>
      </div>
    );
  }

  const replyFallbackChoices = filtered.replyModels.filter(
    (m) => m.can_reply && m.model_id !== draft.reply_model_id && !draft.reply_fallback_chain.includes(m.model_id),
  );
  const writerFallbackChoices = filtered.writerModels.filter(
    (m) => m.can_write && m.model_id !== draft.writer_model_id && !draft.writer_fallback_chain.includes(m.model_id),
  );

  return (
    <div className="space-y-4">
      {/* Header / Effective summary */}
      <div className={cn(CARD, "space-y-3")}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-ink">AI &amp; Memory Settings</h3>
              <span className={cn("inline-flex rounded-full px-2 py-0.5 text-xs font-medium", badge.className)}>
                {badge.label}
              </span>
              <span className="rounded-full bg-surface-mid px-2 py-0.5 font-mono text-[11px] text-ink-secondary">
                v{saved.config_version}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-ink-muted">
              Saved directly on this agent. Changes never affect other agents in your workspace.
            </p>
          </div>
          <div className="flex items-center gap-2">
            {dirty && (
              <button
                type="button"
                onClick={() => {
                  setDraft(saved);
                  setError(null);
                  setSavedBanner(false);
                }}
                disabled={saving}
                className={BTN_SECONDARY}
              >
                Reset
              </button>
            )}
            <button
              type="button"
              onClick={handleSave}
              disabled={saveDisabled}
              className={BTN_PRIMARY}
            >
              {saving ? "Saving…" : "Save AI settings"}
            </button>
          </div>
        </div>

        {/* Effective runtime summary strip */}
        <div className="grid gap-2 rounded-xl border border-border-subtle bg-surface-mid/50 p-3 text-xs sm:grid-cols-4">
          <SummaryCell label="Engine" value={engineName(effective.engine)} />
          <SummaryCell label="Reply model" value={displayModelName(effective.reply_model_id)} />
          <SummaryCell
            label="Writer"
            value={
              effective.writer_mode === "specialised"
                ? "Specialised (3 categories)"
                : displayModelName(effective.writer_model_id)
            }
          />
          <SummaryCell
            label="Embedding (fixed)"
            value={`${effective.embedding_model_id ?? FIXED_EMBEDDING_MODEL} · ${effective.embedding_dims ?? FIXED_EMBEDDING_DIMS}d`}
            mono
          />
        </div>
      </div>

      {/* 409 Optimistic concurrency conflict banner */}
      {conflictMsg && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
            <div>
              <p className="font-semibold">Settings changed in another tab</p>
              <p className="text-xs">{conflictMsg}</p>
            </div>
          </div>
          <button type="button" onClick={handleReload} disabled={reloading} className={BTN_SECONDARY}>
            <RefreshCw size={14} className={reloading ? "animate-spin" : ""} aria-hidden="true" />
            Reload latest
          </button>
        </div>
      )}

      {/* Missing prerequisites (never hidden or silently substituted) */}
      {prerequisites.length > 0 && (
        <div role="alert" className="space-y-2 rounded-xl border border-danger/25 bg-danger/5 p-4">
          <p className="flex items-center gap-2 text-sm font-semibold text-danger">
            <ShieldAlert size={16} aria-hidden="true" />
            Action needed before everything can run
          </p>
          <ul className="space-y-2">
            {prerequisites.map((n, idx) => (
              <li key={`${n.code}-${idx}`} className="text-xs text-ink">
                <p className="font-semibold">{n.title}</p>
                <p className="text-ink-secondary">{n.detail}</p>
                <p className="mt-0.5 text-ink-muted">{n.fixHint}</p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-danger/20 bg-danger/5 px-4 py-3 text-sm text-danger">
          {error}
        </div>
      )}
      {savedBanner && !dirty && (
        <div role="status" className="rounded-xl border border-success/20 bg-success/5 px-4 py-2.5 text-xs font-medium text-success">
          AI &amp; memory settings saved (v{saved.config_version}).
        </div>
      )}

      {/* Core controls */}
      <div className={cn(CARD, "space-y-4")}>
        <div className="grid gap-4 md:grid-cols-2">
          <Field
            id="agent-preset"
            label="Preset"
            hint="A suggestion only. Picking one fills in the models, and you can change them."
          >
            <Select
              id="agent-preset"
              aria-labelledby="agent-preset-label"
              value={draft.preset_id}
              onChange={(v) => handlePresetChange(v as PresetId)}
              options={[
                ...filtered.presets.map((p) => ({
                  value: p.id,
                  label: p.id === suggestedId ? `${p.label} (Suggested)` : p.label,
                })),
                // A saved agent on a retired preset still shows its name.
                ...(filtered.presets.some((p) => p.id === draft.preset_id)
                  ? []
                  : [{ value: draft.preset_id, label: `${draft.preset_id} (not selectable)`, disabled: true }]),
              ]}
            />
          </Field>

          <Field id="agent-reply-model" label="Reply model" error={pickErrors.reply_model_id}>
            <Select
              id="agent-reply-model"
              aria-labelledby="agent-reply-model-label"
              placeholder="Choose a reply model"
              value={draft.reply_model_id ?? ""}
              onChange={(v) => updateDraft((p) => ({ ...p, reply_model_id: v }))}
              options={pickerSelectOptions(picker?.replyModels ?? [], {
                id: draft.reply_model_id,
                name: displayModelName(draft.reply_model_id),
              })}
            />
          </Field>

          <Field
            id="agent-memory-engine"
            label="Memory engine"
            hint="Moving a saved agent to another engine is done with a migration preview."
            error={pickErrors.memory_engine_id}
          >
            <Select
              id="agent-memory-engine"
              aria-labelledby="agent-memory-engine-label"
              placeholder="Choose a memory engine"
              value={draft.engine}
              onChange={(v) => handleEngineChange(v as NewAgentEngineId)}
              options={pickerSelectOptions(picker?.engines ?? [], { id: draft.engine, name: engineName(draft.engine) })}
            />
          </Field>

          {draft.writer_mode === "single" ? (
            <Field
              id="agent-writer-model"
              label="Memory writer"
              hint="Turns chats into memories."
              error={pickErrors.memory_writer_model_id}
            >
              <Select
                id="agent-writer-model"
                aria-labelledby="agent-writer-model-label"
                placeholder="Choose a memory writer"
                value={draft.writer_model_id ?? ""}
                onChange={(v) => updateDraft((p) => ({ ...p, writer_model_id: v }))}
                options={pickerSelectOptions(
                  picker?.writers ?? [],
                  draft.writer_model_id ? { id: draft.writer_model_id, name: displayModelName(draft.writer_model_id) } : null,
                )}
              />
            </Field>
          ) : (
            <div className="rounded-xl border border-border-subtle bg-surface-mid/50 px-3 py-2 text-xs text-ink-secondary">
              Specialised writers are active (semantic, episodic, procedural). Edit them in Advanced below.
            </div>
          )}

          <Field
            id="agent-embedding-fixed"
            label="Embedding model (fixed)"
            hint="Fixed for every agent so vector indexes never mix."
          >
            <p
              id="agent-embedding-fixed"
              className="rounded-xl border border-border-subtle bg-surface-mid px-3 py-2 font-mono text-xs text-ink"
            >
              {FIXED_EMBEDDING_MODEL} · {FIXED_EMBEDDING_DIMS} dims
            </p>
          </Field>

          <Field id="agent-config-language" label="Language">
            <SegmentedControl
              id="agent-config-language"
              aria-labelledby="agent-config-language-label"
              value={draft.language}
              onChange={(v) => updateDraft((p) => ({ ...p, language: v }))}
              options={[
                ...(LANGUAGES.some((l) => l.value === draft.language) ? [] : [{ value: draft.language, label: draft.language }]),
                ...LANGUAGES.map((l) => ({ value: l.value, label: LANGUAGE_LABEL[l.value] ?? l.label })),
              ]}
            />
          </Field>
        </div>

        <div className="flex items-center justify-between gap-4 border-t border-border-subtle pt-4">
          <div>
            <p className="text-sm font-medium text-ink">Long-term memory</p>
            <p className="text-xs text-ink-secondary">
              Remembers facts about each person across conversations, subject to privacy rules.
            </p>
          </div>
          <SwitchPill
            on={draft.memory_enabled}
            onChange={(next) => updateDraft((p) => ({ ...p, memory_enabled: next }))}
            aria-label="Toggle long-term memory"
          />
        </div>
      </div>

      {/* Extraction controls & weekly memory tidy-up */}
      <MemoryExtractionPanel
        agentId={agentId}
        value={extractionDraft}
        weeklyTidyEnabled={weeklyTidyEnabled}
        writerModelId={draft.writer_model_id}
        hasUnsavedChanges={dirty}
        disabled={saving}
        onChange={(nextExtraction) => updateDraft((p) => ({ ...p, memory_extraction: nextExtraction }))}
        onWeeklyTidyChange={(enabled) => updateDraft((p) => ({ ...p, weekly_tidy_enabled: enabled }))}
      />

      {/* Memory categories, retrieval tuning & ranking decay (Phase 4, reversible) */}
      <MemoryRetrievalPanel
        agentId={agentId}
        writerModelId={draft.writer_model_id}
        categories={categoriesDraft}
        retrieval={retrievalDraft}
        decay={decayDraft}
        disabled={saving}
        onCategoriesChange={(next) => updateDraft((p) => ({ ...p, memory_categories: next }))}
        onRetrievalChange={(next) => updateDraft((p) => ({ ...p, retrieval_config: next }))}
        onDecayChange={(next) => updateDraft((p) => ({ ...p, memory_decay: next }))}
      />

      {/* Honest model comparison: reference pricing + real measured latency/accuracy only */}
      <ModelComparisonTable
        selectedReplyId={draft.reply_model_id}
        selectedWriterId={draft.writer_model_id}
      />

      {/* Permission restrictions hint */}
      {filtered.restrictedFields.length > 0 && (
        <div className="flex items-start gap-2 rounded-xl border border-border-subtle bg-surface-mid/40 px-4 py-2.5 text-xs text-ink-secondary">
          <Lock size={14} className="mt-0.5 shrink-0 text-ink-muted" aria-hidden="true" />
          <p>
            Managed by your Anril administrator: {filtered.restrictedFields.join(", ")}.
          </p>
        </div>
      )}

      {/* Collapsible Advanced section */}
      <div className={CARD}>
        <button
          type="button"
          onClick={() => setAdvancedOpen((v) => !v)}
          aria-expanded={advancedOpen}
          className="flex w-full items-center justify-between text-left"
        >
          <span>
            <span className="block text-sm font-semibold text-ink">Advanced</span>
            <span className="block text-xs text-ink-muted">
              Extraction timing, specialised writers, small-talk routing, fallback chains and retention.
            </span>
          </span>
          {advancedOpen ? <ChevronDown size={18} className="text-ink-muted" /> : <ChevronRight size={18} className="text-ink-muted" />}
        </button>

        {advancedOpen && (
          <div className="mt-5 space-y-6 border-t border-border-subtle pt-5">
            {/* Extraction timing */}
            <section className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-sm font-semibold text-ink">Extraction timing</h4>
                {!policy.allow_advanced_timing && (
                  <span className="text-[11px] text-ink-muted">Locked by policy</span>
                )}
              </div>
              <SegmentedControl
                id="extraction-timing-mode"
                aria-label="Extraction timing mode"
                value={draft.extraction_timing.mode}
                onChange={(mode) => {
                  if (!policy.allow_advanced_timing) return;
                  updateDraft((p) => ({
                    ...p,
                    extraction_timing: { ...p.extraction_timing, mode },
                  }));
                }}
                options={TIMING_OPTIONS}
              />
              {draft.extraction_timing.mode !== "per_exchange" && (
                <div className="grid gap-3 sm:grid-cols-3">
                  <Field id="timing-batch-size" label="Batch size" hint="Messages per write.">
                    <input
                      id="timing-batch-size"
                      type="number"
                      min={1}
                      disabled={!policy.allow_advanced_timing}
                      value={draft.extraction_timing.batch_size ?? ""}
                      onChange={(e) =>
                        updateDraft((p) => ({
                          ...p,
                          extraction_timing: {
                            ...p.extraction_timing,
                            batch_size: e.target.value ? Number(e.target.value) : null,
                          },
                        }))
                      }
                      className={INPUT}
                    />
                  </Field>
                  <Field id="timing-inactivity" label="Idle delay (sec)">
                    <input
                      id="timing-inactivity"
                      type="number"
                      min={1}
                      disabled={!policy.allow_advanced_timing}
                      value={draft.extraction_timing.inactivity_seconds ?? ""}
                      onChange={(e) =>
                        updateDraft((p) => ({
                          ...p,
                          extraction_timing: {
                            ...p.extraction_timing,
                            inactivity_seconds: e.target.value ? Number(e.target.value) : null,
                          },
                        }))
                      }
                      className={INPUT}
                    />
                  </Field>
                  <Field id="timing-max-delay" label="Max delay (sec)">
                    <input
                      id="timing-max-delay"
                      type="number"
                      min={1}
                      disabled={!policy.allow_advanced_timing}
                      value={draft.extraction_timing.max_delay_seconds ?? ""}
                      onChange={(e) =>
                        updateDraft((p) => ({
                          ...p,
                          extraction_timing: {
                            ...p.extraction_timing,
                            max_delay_seconds: e.target.value ? Number(e.target.value) : null,
                          },
                        }))
                      }
                      className={INPUT}
                    />
                  </Field>
                </div>
              )}
            </section>

            {/* Specialised writers (Ninai only) */}
            {draft.engine === "ninai" && (
              <section className="space-y-3 border-t border-border-subtle pt-4">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <h4 className="text-sm font-semibold text-ink">Specialised writers (Ninai only)</h4>
                    <p className="text-xs text-ink-secondary">
                      Assign separate writer models for semantic, episodic, and procedural memories.
                    </p>
                  </div>
                  <SwitchPill
                    on={draft.writer_mode === "specialised"}
                    disabled={!policy.allow_specialised_writers}
                    onChange={(next) =>
                      updateDraft((p) => {
                        const fallbackWriter = p.writer_model_id ?? "";
                        if (next) {
                          return {
                            ...p,
                            writer_mode: "specialised",
                            writer_model_id: null,
                            specialised_writers: p.specialised_writers ?? {
                              semantic: fallbackWriter,
                              episodic: fallbackWriter,
                              procedural: fallbackWriter,
                            },
                          };
                        }
                        return {
                          ...p,
                          writer_mode: "single",
                          writer_model_id: p.specialised_writers?.semantic || fallbackWriter || null,
                          specialised_writers: null,
                        };
                      })
                    }
                    aria-label="Toggle specialised writers"
                  />
                </div>
                {draft.writer_mode === "specialised" && draft.specialised_writers && (
                  <div className="grid gap-3 md:grid-cols-3">
                    {MEMORY_CATEGORIES.map((category: MemoryCategory) => (
                      <Field
                        key={category}
                        id={`writer-${category}`}
                        label={category.charAt(0).toUpperCase() + category.slice(1)}
                        hint={draft.specialised_writers?.[category] ? undefined : "Choose a writer to save."}
                      >
                        <Select
                          id={`writer-${category}`}
                          aria-labelledby={`writer-${category}-label`}
                          placeholder="Choose a memory writer"
                          disabled={!policy.allow_specialised_writers}
                          value={draft.specialised_writers?.[category] ?? ""}
                          onChange={(v) =>
                            updateDraft((p) => ({
                              ...p,
                              specialised_writers: p.specialised_writers
                                ? { ...p.specialised_writers, [category]: v }
                                : { semantic: v, episodic: v, procedural: v },
                            }))
                          }
                          options={filtered.writerModels
                            .filter((m) => m.can_write || m.model_id === draft.specialised_writers?.[category])
                            .map((m) => ({
                              value: m.model_id,
                              label: modelOptionLabel(m, keyReasons),
                              disabled: (!m.selectable || keyReasons.has(m.model_id)) && m.model_id !== draft.specialised_writers?.[category],
                            }))}
                        />
                      </Field>
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* Small-talk routing (OFF default) */}
            <section className="space-y-3 border-t border-border-subtle pt-4">
              <div className="flex items-center justify-between gap-4">
                <div>
                  <h4 className="text-sm font-semibold text-ink">Small-talk routing</h4>
                  <p className="text-xs text-ink-secondary">
                    Route casual greetings to a lighter model without calling an extra classifier. Off by default.
                  </p>
                </div>
                <SwitchPill
                  on={draft.small_talk_enabled}
                  disabled={!policy.allow_small_talk}
                  onChange={(next) =>
                    updateDraft((p) => ({
                      ...p,
                      small_talk_enabled: next,
                      small_talk_model_id: next
                        ? p.small_talk_model_id
                        : null,
                    }))
                  }
                  aria-label="Toggle small-talk routing"
                />
              </div>
              {draft.small_talk_enabled && (
                <div className="max-w-sm">
                  <Field
                    id="small-talk-model-id"
                    label="Small-talk reply model"
                    hint={smallTalkMissing ? "Choose a model to save." : undefined}
                  >
                    <Select
                      id="small-talk-model-id"
                      aria-labelledby="small-talk-model-id-label"
                      placeholder="Choose a small-talk model"
                      disabled={!policy.allow_small_talk}
                      value={draft.small_talk_model_id ?? ""}
                      onChange={(v) => updateDraft((p) => ({ ...p, small_talk_model_id: v || null }))}
                      options={filtered.replyModels.map((m) => ({
                        value: m.model_id,
                        label: modelOptionLabel(m, keyReasons),
                        disabled: (!m.selectable || keyReasons.has(m.model_id)) && m.model_id !== draft.small_talk_model_id,
                      }))}
                    />
                  </Field>
                </div>
              )}
            </section>

            {/* Independent ordered fallback chains (OFF / empty default) */}
            <section className="space-y-4 border-t border-border-subtle pt-4">
              <div className="flex items-center justify-between">
                <div>
                  <h4 className="text-sm font-semibold text-ink">Fallback chains</h4>
                  <p className="text-xs text-ink-secondary">
                    Independent ordered retry lists for replies and memory writers. Off (empty) by default.
                  </p>
                </div>
                {!policy.allow_fallbacks && <span className="text-[11px] text-ink-muted">Locked by policy</span>}
              </div>

              <FallbackChainEditor
                label="Reply fallback chain"
                chain={draft.reply_fallback_chain}
                options={replyFallbackChoices.map((m) => ({
                  value: m.model_id,
                  label: modelOptionLabel(m, keyReasons),
                  disabled: !m.selectable || keyReasons.has(m.model_id),
                }))}
                pendingValue={pendingReplyFallback}
                onPendingChange={setPendingReplyFallback}
                onAdd={(id) => addFallback("reply_fallback_chain", id)}
                onRemove={(id) => removeFallback("reply_fallback_chain", id)}
                onMove={(idx, delta) => moveFallback("reply_fallback_chain", idx, delta)}
                labelFor={displayModelName}
                disabled={!policy.allow_fallbacks}
              />

              <FallbackChainEditor
                label="Writer fallback chain"
                chain={draft.writer_fallback_chain}
                options={writerFallbackChoices.map((m) => ({
                  value: m.model_id,
                  label: modelOptionLabel(m, keyReasons),
                  disabled: !m.selectable || keyReasons.has(m.model_id),
                }))}
                pendingValue={pendingWriterFallback}
                onPendingChange={setPendingWriterFallback}
                onAdd={(id) => addFallback("writer_fallback_chain", id)}
                onRemove={(id) => removeFallback("writer_fallback_chain", id)}
                onMove={(idx, delta) => moveFallback("writer_fallback_chain", idx, delta)}
                labelFor={displayModelName}
                disabled={!policy.allow_fallbacks}
              />
            </section>

            {/* Cross-agent memory sharing: not available yet (the server refuses it), so not offered. */}

            {/* Separate retention days */}
            <section className="space-y-3 border-t border-border-subtle pt-4">
              <div className="flex items-center justify-between">
                <h4 className="text-sm font-semibold text-ink">Retention settings</h4>
                {!policy.allow_retention_edit && (
                  <span className="text-[11px] text-ink-muted">Locked by policy</span>
                )}
              </div>
              <div className="grid gap-4 sm:grid-cols-3">
                <Field
                  id="retention-memory-days"
                  label="Memory retention (days)"
                  hint={
                    policy.max_retention_memory_days
                      ? `Maximum allowed: ${policy.max_retention_memory_days} days. Blank uses workspace default.`
                      : "Blank uses workspace default."
                  }
                >
                  <input
                    id="retention-memory-days"
                    type="number"
                    min={1}
                    max={policy.max_retention_memory_days ?? undefined}
                    disabled={!policy.allow_retention_edit}
                    value={draft.retention_memory_days ?? ""}
                    onChange={(e) =>
                      updateDraft((p) => ({
                        ...p,
                        retention_memory_days: e.target.value ? Number(e.target.value) : null,
                      }))
                    }
                    className={INPUT}
                  />
                </Field>
                <Field
                  id="retention-chat-days"
                  label="Chat retention (days)"
                  hint={
                    policy.max_retention_chat_days
                      ? `Maximum allowed: ${policy.max_retention_chat_days} days. Blank uses workspace default.`
                      : "Blank uses workspace default."
                  }
                >
                  <input
                    id="retention-chat-days"
                    type="number"
                    min={1}
                    max={policy.max_retention_chat_days ?? undefined}
                    disabled={!policy.allow_retention_edit}
                    value={draft.retention_chat_days ?? ""}
                    onChange={(e) =>
                      updateDraft((p) => ({
                        ...p,
                        retention_chat_days: e.target.value ? Number(e.target.value) : null,
                      }))
                    }
                    className={INPUT}
                  />
                </Field>
                <Field
                  id="memory-expiration-date"
                  label="Memory expiration date"
                  hint="Optional fixed date (YYYY-MM-DD). Stored in config; automatic enforcement activates only when expiration upkeep is enabled for this runtime."
                >
                  <input
                    id="memory-expiration-date"
                    type="date"
                    disabled={!policy.allow_retention_edit}
                    value={draft.memory_expiration_date ?? ""}
                    onChange={(e) =>
                      updateDraft((p) => ({
                        ...p,
                        memory_expiration_date: e.target.value || null,
                      }))
                    }
                    className={INPUT}
                  />
                </Field>
              </div>
            </section>
          </div>
        )}
      </div>

      {/* Preview of consequential changes before save */}
      {diffs.length > 0 && (
        <div className="space-y-2 rounded-2xl border border-amber-200 bg-amber-50/70 p-4">
          <p className="text-sm font-semibold text-amber-900">
            Preview changes before saving ({diffs.length})
          </p>
          <ul className="space-y-2">
            {diffs.map((d) => (
              <li
                key={d.field}
                className="rounded-xl border border-amber-200/80 bg-white px-3 py-2 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-ink">{d.label}</span>
                  <span
                    className={cn(
                      "rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase",
                      d.impact === "high"
                        ? "bg-danger/10 text-danger"
                        : d.impact === "medium"
                          ? "bg-amber-100 text-amber-800"
                          : "bg-surface-mid text-ink-secondary",
                    )}
                  >
                    {d.impact} impact
                  </span>
                </div>
                <p className="mt-1 text-ink-secondary">
                  <span className="line-through opacity-70">{d.from}</span> →{" "}
                  <span className="font-medium text-ink">{d.to}</span>
                </p>
                <p className="mt-0.5 text-ink-muted">{d.consequence}</p>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function SummaryCell({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <p className="text-[11px] font-medium text-ink-muted">{label}</p>
      <p className={cn("truncate text-xs font-semibold text-ink", mono && "font-mono")}>{value}</p>
    </div>
  );
}

function FallbackChainEditor({
  label,
  chain,
  options,
  pendingValue,
  onPendingChange,
  onAdd,
  onRemove,
  onMove,
  labelFor,
  disabled,
}: {
  label: string;
  chain: string[];
  options: { value: string; label: string; disabled?: boolean }[];
  pendingValue: string;
  onPendingChange: (v: string) => void;
  onAdd: (id: string) => void;
  onRemove: (id: string) => void;
  onMove: (index: number, delta: number) => void;
  labelFor: (id: string) => string;
  disabled: boolean;
}) {
  return (
    <div className="space-y-2 rounded-xl border border-border-subtle p-3">
      <p className="text-xs font-semibold text-ink">{label}</p>
      {chain.length === 0 ? (
        <p className="text-xs text-ink-muted">Off (no fallback models configured).</p>
      ) : (
        <ol className="space-y-1.5">
          {chain.map((id, idx) => (
            <li
              key={id}
              className="flex items-center justify-between gap-2 rounded-lg border border-border-subtle bg-surface-mid/40 px-2.5 py-1.5 text-xs"
            >
              <span className="truncate font-medium text-ink">
                <span className="mr-1.5 font-mono text-ink-muted">{idx + 1}.</span>
                {labelFor(id)}
              </span>
              {!disabled && (
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    aria-label={`Move ${labelFor(id)} up`}
                    disabled={idx === 0}
                    onClick={() => onMove(idx, -1)}
                    className="rounded p-1 text-ink-secondary hover:bg-white disabled:opacity-30"
                  >
                    <ArrowUp size={13} />
                  </button>
                  <button
                    type="button"
                    aria-label={`Move ${labelFor(id)} down`}
                    disabled={idx === chain.length - 1}
                    onClick={() => onMove(idx, 1)}
                    className="rounded p-1 text-ink-secondary hover:bg-white disabled:opacity-30"
                  >
                    <ArrowDown size={13} />
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove ${labelFor(id)}`}
                    onClick={() => onRemove(id)}
                    className="rounded p-1 text-danger hover:bg-danger/10"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              )}
            </li>
          ))}
        </ol>
      )}
      {!disabled && options.length > 0 && (
        <div className="flex items-center gap-2 pt-1">
          <div className="min-w-0 flex-1">
            <Select
              aria-label={`Add model to ${label}`}
              value={pendingValue}
              onChange={onPendingChange}
              placeholder="Select a fallback model…"
              options={options}
            />
          </div>
          <button
            type="button"
            disabled={!pendingValue}
            onClick={() => onAdd(pendingValue)}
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
