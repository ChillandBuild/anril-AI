"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Archive, GitCompareArrows, RotateCcw, Trash2 } from "lucide-react";
import { useSettingsScreen } from "@/lib/settingsScreen";
import { cn } from "@/lib/utils";
import { companionKbApi, companionsApi, type ApiError, type Companion, type CompanionModel, type CompanionStatus, type KbCollection } from "@/lib/api";
import {
  agentConfigApi,
  type AgentConfig,
  type CatalogPayload,
  type CustomerAllowedPolicy,
  type EffectiveConfig,
} from "@/lib/agentConfigApi";
import { LANGUAGES, LANGUAGE_LABEL, MOODS, changedFields, collectionIdOf, isLegacyCompanion, linesToList, answerModeOf, genericHandoff, handoffLineOf, withIndustry, type AnswerMode } from "@/components/agents/characterForm";
import { saveErrorMessage } from "@/components/agents/formErrors";
import { BTN_PRIMARY, BTN_SECONDARY, CARD, Field, INPUT, StatusPill } from "@/components/agents/ui";
import { CharacterDeleteDialog } from "@/components/agents/CharacterDeleteDialog";
import { AgentConfigPanel } from "@/components/agents/AgentConfigPanel";
import { ConfigHistory } from "@/components/agents/ConfigHistory";
import { MigrationPreviewDialog } from "@/components/agents/MigrationPreviewDialog";
import { Select } from "@/components/ui/Select";
import { SegmentedControl, type SegmentOption } from "@/components/ui/SegmentedControl";

/** Status dots: grey Draft, green Live, amber Paused. */
export const STATUS_OPTIONS: { value: CompanionStatus; label: string; dot: string }[] = [
  { value: "draft", label: "Draft", dot: "#94a3b8" },
  { value: "live", label: "Live", dot: "#15803d" },
  { value: "paused", label: "Paused", dot: "#d97706" },
];

type Tab = "persona" | "memory" | "knowledge" | "ai-config";
type Errors = Record<string, string>;

const BASE_TABS: { id: Tab; label: string }[] = [
  { id: "persona", label: "Persona" },
  { id: "memory", label: "Memory" },
  { id: "knowledge", label: "Knowledge" },
];

export interface CharacterEditorProps {
  initial: Companion;
  initialAgentConfig?: AgentConfig | null;
  initialEffectiveConfig?: EffectiveConfig | null;
  initialAllowedPolicy?: CustomerAllowedPolicy | null;
  initialCatalog?: CatalogPayload | null;
}

/**
 * Edit one character. Example: the owner opens Maya, sets
 * default mood to warm, picks the "Product guides" collection, sets Live, Save →
 * one PATCH with just those three fields. Switching "Answer from its own reasoning"
 * off sends just { own_reasoning: false }.
 */
export function CharacterEditor({
  initial,
  initialAgentConfig,
  initialEffectiveConfig,
  initialAllowedPolicy,
  initialCatalog,
}: CharacterEditorProps) {
  const settingsScreen = useSettingsScreen();
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [tab, setTab] = useState<Tab>("persona");
  const [errors, setErrors] = useState<Errors>({});
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [justSaved, setJustSaved] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [agentConfig, setAgentConfig] = useState<AgentConfig | null>(initialAgentConfig ?? null);
  const [effectiveConfig, setEffectiveConfig] = useState<EffectiveConfig | null>(initialEffectiveConfig ?? null);
  const [allowedPolicy, setAllowedPolicy] = useState<CustomerAllowedPolicy | null>(initialAllowedPolicy ?? null);
  const [catalog, setCatalog] = useState<CatalogPayload | null>(initialCatalog ?? null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [configLoadError, setConfigLoadError] = useState<string | null>(null);
  const [migrationOpen, setMigrationOpen] = useState(false);
  // The panel keeps its own copy of the settings: a new number makes it start again from freshly loaded ones.
  const [loads, setLoads] = useState(0);
  const [saves, setSaves] = useState(0);
  const router = useRouter();
  const archived = Boolean(saved.archived_at);

  const loadAgentConfig = useCallback(async () => {
    setConfigLoadError(null);
    setCatalogError(null);
    const [cfgRes, catRes] = await Promise.allSettled([
      agentConfigApi.getConfig(saved.id),
      agentConfigApi.getCatalog(),
    ]);

    if (cfgRes.status === "fulfilled") {
      const bundle = cfgRes.value;
      setAgentConfig(bundle.config ?? null);
      setEffectiveConfig(bundle.effective);
      setLoads((n) => n + 1);
      if (bundle.allowed) setAllowedPolicy(bundle.allowed);
      if (bundle.catalog) {
        setCatalog(bundle.catalog);
        setCatalogError(null);
      } else if (catRes.status === "fulfilled") {
        setCatalog(catRes.value);
        setCatalogError(
          catRes.value.policy_configured === false
            ? "Could not load your model choices, so changes are paused."
            : null,
        );
      } else {
        setCatalog(null);
        setCatalogError("Could not load your model choices, so changes are paused.");
      }
    } else {
      const status = (cfgRes.reason as { status?: number } | undefined)?.status;
      // 503: the server has no settings store yet, so there is nothing to show or retry.
      if (status !== 404 && status !== 503) {
        setConfigLoadError("Could not load your model choices, so changes are paused.");
      }
    }
  }, [saved.id]);

  useEffect(() => {
    if (initialAgentConfig !== undefined || initialEffectiveConfig !== undefined) return;
    loadAgentConfig();
  }, [initialAgentConfig, initialEffectiveConfig, loadAgentConfig]);

  const legacyPinned = settingsScreen && effectiveConfig?.mode === "legacy_pinned" && isLegacyCompanion(saved);
  const tabs = settingsScreen && (agentConfig || legacyPinned)
    ? [...BASE_TABS, { id: "ai-config" as Tab, label: "AI & Memory Settings" }]
    : BASE_TABS;

  const restore = async () => {
    setRestoring(true);
    setMessage("");
    try {
      const back = await companionsApi.restore(saved.id);
      setSaved(back);
      setDraft(back);
    } catch (err) {
      setMessage((err as Error).message || "Could not restore this character.");
    } finally {
      setRestoring(false);
    }
  };

  const changes = changedFields(saved, draft);
  const dirty = Object.keys(changes).length > 0;

  const set = <K extends keyof Companion>(key: K, value: Companion[K]) => {
    setDraft((d) => ({ ...d, [key]: value }));
    setErrors((e) => (e[key as string] ? { ...e, [key as string]: "" } : e));
    setJustSaved(false);
  };

  const save = async () => {
    setSaving(true);
    setMessage("");
    setErrors({});
    try {
      const updated = await companionsApi.update(saved.id, changes);
      setSaved(updated);
      setDraft(updated);
      setJustSaved(true);
    } catch (err) {
      const { fields, message: msg } = saveErrorMessage(err);
      setErrors(fields);
      setMessage(msg);
      // Jump to the tab that holds the first bad field.
      const first = Object.keys(fields)[0];
      if (first) setTab(tabOf(first));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className={cn(CARD, "flex flex-wrap items-center gap-3")}>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h2 className="truncate text-base font-semibold text-ink">{saved.name}</h2>
            <StatusPill status={saved.status} />
          </div>
          <p className="text-xs text-ink-muted">Draft characters work only in the Playground. Live ones answer on your site.</p>
        </div>
        {!archived && (
          <div className="flex items-center gap-2 text-sm text-ink-secondary">
            <span id="character-status-label">Status</span>
            <SegmentedControl
              aria-labelledby="character-status-label"
              value={draft.status}
              onChange={(v) => set("status", v)}
              options={STATUS_OPTIONS}
            />
          </div>
        )}
        {archived ? (
          <button type="button" onClick={restore} disabled={restoring} className={BTN_PRIMARY}>
            <RotateCcw size={15} aria-hidden="true" />
            {restoring ? "Restoring…" : "Restore as Draft"}
          </button>
        ) : (
          <button type="button" onClick={() => setDeleting(true)} className={BTN_SECONDARY} aria-label={`Delete ${saved.name}`}>
            <Trash2 size={15} aria-hidden="true" />
            Delete
          </button>
        )}
        <button type="button" onClick={save} disabled={!dirty || saving} className={BTN_PRIMARY}>
          {saving ? "Saving…" : "Save"}
        </button>
        <span aria-live="polite" className="sr-only">
          {justSaved ? "Saved" : ""}
        </span>
        {justSaved && !dirty && <span className="text-xs text-success">Saved</span>}
      </div>

      {archived && (
        <div role="status" className="flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-800">
          <Archive size={15} aria-hidden="true" />
          This character is archived. It doesn&apos;t answer anyone. Restore it to use it again.
        </div>
      )}
      {deleting && (
        <CharacterDeleteDialog
          character={saved}
          onClose={() => setDeleting(false)}
          onDone={(choice) => router.push(`/dashboard/agents/characters${choice === "archive" ? "?tab=archived" : ""}`)}
        />
      )}

      {message && (
        <div role="alert" className="rounded-xl border border-danger/20 bg-danger/5 px-4 py-3 text-sm text-danger">
          {message}
        </div>
      )}

      {configLoadError && !agentConfig && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-danger/20 bg-danger/5 px-4 py-3 text-xs text-danger"
        >
          <span>{configLoadError}</span>
          <button type="button" onClick={loadAgentConfig} className={BTN_SECONDARY}>
            Retry
          </button>
        </div>
      )}

      <div role="tablist" aria-label="Character settings" className="flex gap-1 overflow-x-auto border-b border-border-subtle whitespace-nowrap">
        {tabs.map((t) => {
          const hasError = Object.keys(errors).some((f) => errors[f] && tabOf(f) === t.id);
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`tab-${t.id}`}
              aria-selected={tab === t.id}
              aria-controls={`panel-${t.id}`}
              onClick={() => setTab(t.id)}
              className={cn(
                "-mb-px shrink-0 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition-colors",
                tab === t.id ? "border-primary text-primary" : "border-transparent text-ink-secondary hover:text-ink",
              )}
            >
              {t.label}
              {hasError && <span className="ml-1.5 inline-block h-1.5 w-1.5 rounded-full bg-danger align-middle" aria-label="has errors" />}
            </button>
          );
        })}
      </div>

      {settingsScreen && tab === "ai-config" && agentConfig && effectiveConfig ? (
        <div role="tabpanel" id="panel-ai-config" aria-labelledby="tab-ai-config" className="space-y-4">
          <AgentConfigPanel
            key={loads}
            agentId={saved.id}
            initialConfig={agentConfig}
            initialEffective={effectiveConfig}
            allowedPolicy={allowedPolicy}
            catalog={catalog}
            catalogError={catalogError}
            onReload={async () => {
              await loadAgentConfig();
              setSaves((n) => n + 1);   // the history below shows the other person's version too
            }}
            onSaved={(nextCfg, nextEff) => {
              setAgentConfig(nextCfg);
              setEffectiveConfig(nextEff);
              setSaves((n) => n + 1);
            }}
          />
          {effectiveConfig.mode !== "legacy_pinned" && (
            <section id="settings-history" aria-label="Settings history" className="scroll-mt-4 space-y-3">
              <h2 className="text-sm font-semibold text-ink">Settings history</h2>
              <ConfigHistory key={saves} characterId={saved.id} onRestored={() => void loadAgentConfig()} />
            </section>
          )}
        </div>
      ) : (
        <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className={CARD}>
          {tab === "persona" && <PersonaTab draft={draft} set={set} errors={errors} />}
          {tab === "memory" && <MemoryTab draft={draft} set={set} errors={errors} />}
          {tab === "knowledge" && <KnowledgeTab draft={draft} set={set} errors={errors} />}
          {tab === "ai-config" && legacyPinned && !agentConfig && (
            <div className="space-y-2 text-sm text-ink-secondary">
              <h2 className="font-semibold text-ink">Current AI &amp; memory settings</h2>
              <p>Memory engine: {effectiveConfig.engine}</p>
              <p>Reply model: {effectiveConfig.reply_model_id ?? saved.model ?? "Not available"}</p>
              <p>This character uses its existing settings. A verified migration is required before these settings can be edited here.</p>
            </div>
          )}
        </div>
      )}

      {legacyPinned && (
        <div className={cn(CARD, "flex flex-wrap items-center justify-between gap-3 border-dashed")}>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-sm font-semibold text-ink">Legacy memory engine pinned</p>
              <span className="rounded-full bg-surface-mid px-2 py-0.5 font-mono text-[11px] text-ink-secondary">
                {effectiveConfig?.engine ?? saved.memory_engine}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-ink-secondary">
              Existing settings stay unchanged until you explicitly run a verified migration.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setMigrationOpen(true)}
            className={BTN_SECONDARY}
          >
            <GitCompareArrows size={15} aria-hidden="true" />
            Preview migration
          </button>
        </div>
      )}

      <MigrationPreviewDialog
        open={legacyPinned && migrationOpen}
        agentId={saved.id}
        agentName={saved.name}
        sourceEngine={(effectiveConfig?.engine as "card" | "card_v2" | "mem0_oss" | "ninai") ?? saved.memory_engine}
        onClose={() => setMigrationOpen(false)}
        onAcknowledged={() => {
          setMigrationOpen(false);
          // Nothing moves yet: the server refuses to run a migration until it can copy into the new engine.
          setMessage("Preview read. Moving memories to the new engine isn't available yet, so nothing has changed.");
        }}
      />
    </div>
  );
}

const MEMORY_FIELDS = new Set(["memory_level", "memory_engine", "history_messages", "privacy_mode", "fact_card"]);
function tabOf(field: string): Tab {
  if (MEMORY_FIELDS.has(field)) return "memory";
  if (field === "knowledge_collection_id" || field === "own_reasoning" || field === "handoff_line" || field === "full_main_resource") return "knowledge";
  return "persona";
}

type TabProps = {
  draft: Companion;
  set: <K extends keyof Companion>(key: K, value: Companion[K]) => void;
  errors: Errors;
};

function invalid(errors: Errors, id: string) {
  return errors[id] ? { "aria-invalid": true, "aria-describedby": `${id}-error` } : {};
}

/** A list field edited as one item per line. Keeps the raw text so typing a newline isn't eaten. */
function ListField({ id, label, hint, value, onChange, errors }: {
  id: string; label: string; hint: string; value: string[]; onChange: (v: string[]) => void; errors: Errors;
}) {
  const [text, setText] = useState(value.join("\n"));
  useEffect(() => {
    if (linesToList(text).join("\n") !== value.join("\n")) setText(value.join("\n"));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- resync only when the saved value changes
  }, [value]);
  return (
    <Field id={id} label={label} hint={hint} error={errors[id]}>
      <textarea
        id={id}
        rows={3}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          onChange(linesToList(e.target.value));
        }}
        className={INPUT}
        {...invalid(errors, id)}
      />
    </Field>
  );
}

function PersonaTab({ draft, set, errors }: TabProps) {
  const text = (id: "name" | "role" | "temperament", label: string, hint: string) => (
    <Field id={id} label={label} hint={hint} error={errors[id]}>
      <input id={id} value={draft[id]} onChange={(e) => set(id, e.target.value)} className={INPUT} {...invalid(errors, id)} />
    </Field>
  );
  const area = (id: "backstory" | "speaking_style", label: string, hint: string) => (
    <Field id={id} label={label} hint={hint} error={errors[id]}>
      <textarea id={id} rows={3} value={draft[id]} onChange={(e) => set(id, e.target.value)} className={INPUT} {...invalid(errors, id)} />
    </Field>
  );
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {text("name", "Name", "What customers see, e.g. Maya.")}
      <Field id="industry" label="Industry" error={errors.industry}>
        <div>
          <SegmentedControl
            id="industry"
            aria-labelledby="industry-label"
            value={draft.industry}
            onChange={(v) => {
              // An empty Rules box gets the industry's starter rules (editable, nothing fixed).
              const next = withIndustry(draft, v);
              set("industry", next.industry);
              if (next.rules !== draft.rules) set("rules", next.rules);
            }}
            options={[
              { value: "general", label: "General" },
              { value: "astrology", label: "Astrology" },
            ]}
          />
        </div>
      </Field>
      <div className="md:col-span-2">{text("role", "Role", "One line, e.g. Friendly guide who answers product questions.")}</div>
      <div className="md:col-span-2">{area("backstory", "Backstory", "Who they are, in a few sentences.")}</div>
      <div className="md:col-span-2">{area("speaking_style", "Speaking style", "How they talk, e.g. warm, short sentences, Tanglish.")}</div>
      <div className="md:col-span-2">
        <ListField id="sample_lines" label="Sample lines" hint="Up to 10, one per line." value={draft.sample_lines} onChange={(v) => set("sample_lines", v)} errors={errors} />
      </div>
      <ListField id="goals" label="Goals" hint="Up to 5, one per line." value={draft.goals} onChange={(v) => set("goals", v)} errors={errors} />
      <ListField id="rules" label="Rules" hint="Up to 40, one per line, 500 characters each." value={draft.rules} onChange={(v) => set("rules", v)} errors={errors} />
      {text("temperament", "Temperament", "e.g. Patient, never preachy.")}
      <Field id="default_mood" label="Default mood" error={errors.default_mood}>
        <Select
          id="default_mood"
          value={draft.default_mood}
          onChange={(v) => set("default_mood", v as Companion["default_mood"])}
          options={MOODS.map((m) => ({ value: m, label: m.charAt(0).toUpperCase() + m.slice(1) }))}
        />
      </Field>
      <Field id="language" label="Language" error={errors.language}>
        <div>
          <SegmentedControl
            id="language"
            aria-labelledby="language-label"
            value={draft.language}
            onChange={(v) => set("language", v)}
            options={[
              ...(LANGUAGES.some((l) => l.value === draft.language) ? [] : [{ value: draft.language, label: draft.language }]),
              ...LANGUAGES.map((l) => ({ value: l.value, label: LANGUAGE_LABEL[l.value] ?? l.label })),
            ]}
          />
        </div>
      </Field>
      <ModelField draft={draft} set={set} errors={errors} />
      <SmallTalkModelField draft={draft} set={set} errors={errors} />
      <label className="flex cursor-pointer items-start gap-2 text-sm font-medium text-ink">
        <input
          type="checkbox"
          id="working_step"
          checked={draft.working_step ?? false}
          onChange={(e) => set("working_step", e.target.checked)}
          className="mt-1 h-3.5 w-3.5 accent-primary"
        />
        <span>
          Think before replying
          <span className="mt-0.5 block text-xs font-normal text-ink-muted">
            Before each real answer the AI writes its working (the facts and steps it used), then the reply. Visitors see
            only the reply; you see the working in the Playground. Slower and costs more per reply.
          </span>
        </span>
      </label>
    </div>
  );
}

/**
 * "AI model" under Language. Example: Jothidar saved on "google/gemini-3.1-flash-lite" and two
 * models offered -> a dropdown of their labels, "Gemini 3.1 Flash Lite" picked. With no Gemini
 * key the list is empty, so the saved model shows read-only (nothing to choose from).
 */
function ModelField({ draft, set, errors }: TabProps) {
  const [models, setModels] = useState<CompanionModel[] | null>(null);   // null = still loading
  useEffect(() => {
    companionsApi
      .models()
      .then((r) => setModels(r.models))
      .catch(() => setModels([]));   // same as "no key": read-only
  }, []);

  const name = draft.name.trim() || "this character";
  const label = (id: string) => models?.find((m) => m.id === id)?.label ?? id;
  const readOnly = models !== null && models.length === 0;
  return (
    <Field
      id="model"
      label="AI model"
      error={errors.model}
      hint={
        readOnly
          ? "Add your Gemini key in Settings to change the model."
          : `Every reply from ${name} uses this model. Try others first in the Playground.`
      }
    >
      {readOnly ? (
        <p id="model" className="rounded-xl border border-border bg-surface-mid px-3 py-2 text-sm text-ink">
          {label(draft.model)}
        </p>
      ) : (
        <Select
          id="model"
          disabled={models === null}
          value={draft.model}
          onChange={(v) => set("model", v)}
          options={[
            // A saved model that is no longer offered stays visible until the owner changes it.
            ...(models ?? []).map((m) => ({ value: m.id, label: m.label })),
            ...((models ?? []).some((m) => m.id === draft.model) ? [] : [{ value: draft.model, label: draft.model }]),
          ]}
        />
      )}
    </Field>
  );
}

/**
 * "Small talk model" under AI model. Example: Jothidar answers chart questions on Gemini 3.8 Flash and
 * "வணக்கம்" / "thanks" on Gemini 3.5 Flash Lite, which costs less. "Same as AI model" = no split.
 */
function SmallTalkModelField({ draft, set }: TabProps) {
  const [models, setModels] = useState<CompanionModel[] | null>(null);
  useEffect(() => {
    companionsApi
      .models()
      .then((r) => setModels(r.models))
      .catch(() => setModels([]));
  }, []);

  const picked = draft.small_talk_model ?? "";
  if (models !== null && models.length === 0) return null;   // no Gemini key: nothing to choose (see AI model)
  return (
    <Field
      id="small_talk_model"
      label="Small talk model"
      hint="Greetings and chit-chat that need no file use this model; real questions use the AI model above."
    >
      <Select
        id="small_talk_model"
        disabled={models === null}
        value={picked}
        onChange={(v) => set("small_talk_model", v || null)}
        options={[
          { value: "", label: "Same as AI model" },
          ...(models ?? []).map((m) => ({ value: m.id, label: m.label })),
          ...(!picked || (models ?? []).some((m) => m.id === picked) ? [] : [{ value: picked, label: picked }]),
        ]}
      />
    </Field>
  );
}

function MemoryTab({ draft, set, errors }: TabProps) {
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <Field id="memory_level" label="Memory level" error={errors.memory_level} hint="Level 2 remembers facts about each person across chats.">
        <div>
          <SegmentedControl
            id="memory_level"
            aria-labelledby="memory_level-label"
            value={String(draft.memory_level) as "1" | "2"}
            onChange={(v) => set("memory_level", Number(v) as 1 | 2)}
            options={[
              { value: "1", label: "Level 1 · recent messages" },
              { value: "2", label: "Level 2 · remembers facts" },
            ]}
          />
        </div>
      </Field>
      <Field id="history_messages" label="Recent messages read" hint="2 to 50. Every reply reads this many recent messages." error={errors.history_messages}>
        <input
          id="history_messages"
          type="number"
          min={2}
          max={50}
          value={draft.history_messages}
          onChange={(e) => set("history_messages", Number(e.target.value))}
          className={INPUT}
          {...invalid(errors, "history_messages")}
        />
      </Field>
      <Field id="privacy_mode" label="Who can read the memory" error={errors.privacy_mode}>
        <Select
          id="privacy_mode"
          value={draft.privacy_mode}
          onChange={(v) => set("privacy_mode", v as "A" | "B")}
          options={[
            { value: "A", label: "You and the character (you can see the facts)" },
            { value: "B", label: "Only the character (private to each person)" },
          ]}
        />
      </Field>
      {process.env.NEXT_PUBLIC_COMPANION_FACT_CARD_ENABLED === "true" && (
        <FactCardField draft={draft} set={set} errors={errors} />
      )}
    </div>
  );
}

/**
 * Memory tab "Customer card". Example: a tuition helper with it on hears "En paiyan 8th padikkiraan" once and
 * still knows "has children" next week. Chart-checked characters (astrology) always keep the card, so for them
 * the box shows ticked and locked.
 */
export function FactCardField({ draft, set }: TabProps) {
  // The saved character has no fact_card key until DRAFT_companion_fact_card.sql runs, and saving one would fail.
  // Hidden until then; it appears by itself once the column exists.
  if (!("fact_card" in draft)) return null;
  const locked = draft.chart_guard ?? false;
  return (
    <label className={`flex items-start gap-2 text-sm font-medium text-ink md:col-span-2 ${locked ? "cursor-not-allowed opacity-70" : "cursor-pointer"}`}>
      <input
        type="checkbox"
        id="fact_card"
        checked={locked || (draft.fact_card ?? false)}
        disabled={locked}
        onChange={(e) => set("fact_card", e.target.checked)}
        className="mt-1 h-3.5 w-3.5 accent-primary"
      />
      <span>
        Customer card
        <span className="mt-0.5 block text-xs font-normal text-ink-muted">
          {locked
            ? "Always on for chart-checked characters."
            : "Remembers what each person says about their life (married, children, work, city) and uses it in later chats. Works while memory is on. Each reply waits a moment longer while the message is read."}
        </span>
      </span>
    </label>
  );
}

function fileCount(n: number): string {
  return `${n} ${n === 1 ? "file" : "files"}`;
}

const ANSWER_MODE_OPTIONS: SegmentOption<AnswerMode>[] = [
  { value: "mixed", label: "Mixed" },
  { value: "strict", label: "Strict" },
];

/** What the character does in each case, for a shop's "Do you deliver on Sundays?" (generic: every
 *  business sees it). Only the last row depends on Mixed / Strict: a fully or partly covered question
 *  is answered the same either way. */
function AnswerModeTable({ mode }: { mode: AnswerMode }) {
  const rows: { files: string; example: string; does: string; changes?: boolean }[] = [
    {
      files: "Fully cover it",
      example: "Your file says: we deliver Monday to Saturday",
      does: "Answers from your files",
    },
    {
      files: "Partly cover it",
      example: "“Can it reach me before Sunday’s party?” Your file has the days, not the advice",
      does: "Uses your file and explains it in its own words",
    },
    {
      files: "Don’t cover it",
      example: "“Can you suggest a gift for my mother?”",
      does: mode === "mixed"
        ? "Answers anyway and says it is its own suggestion"
        : "Hands off to your team instead of answering. Asking back and small talk still work",
      changes: true,
    },
  ];
  return (
    <div className="overflow-hidden rounded-xl border border-border-subtle text-xs" aria-live="polite">
      <div className="hidden grid-cols-[7rem_1fr_1fr] gap-3 bg-surface-mid px-3 py-2 text-ink-muted sm:grid">
        <span>Your files</span><span>Example: &ldquo;Do you deliver on Sundays?&rdquo;</span><span>What it does</span>
      </div>
      {rows.map((r) => (
        <div key={r.files} className="grid gap-1 border-t border-border-subtle px-3 py-2 first:border-t-0 sm:grid-cols-[7rem_1fr_1fr] sm:gap-3 sm:first:border-t">
          <span className="font-medium text-ink">{r.files}</span>
          <span className="text-ink-secondary">{r.example}</span>
          <span className={r.changes ? "font-medium text-primary" : "text-ink"}>{r.does}</span>
        </div>
      ))}
    </div>
  );
}

function KnowledgeTab({ draft, set, errors }: TabProps) {
  const [collections, setCollections] = useState<KbCollection[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const load = useCallback(() => {
    setLoadError("");
    companionKbApi
      .listCollections()
      .then(setCollections)
      .catch((e: ApiError) => setLoadError(e.message || "Could not load the collections."));
  }, []);
  useEffect(load, [load]);

  const current = collectionIdOf(draft);
  const loading = collections === null && !loadError;
  return (
    <div className="max-w-md space-y-5">
      <div className="space-y-1.5">
        <Field
          id="knowledge_collection_id"
          label="Collection"
          hint="The character reads only the files in this collection. Add files on the Upload page."
          error={errors.knowledge_collection_id}
        >
          <Select
            id="knowledge_collection_id"
            value={current ?? ""}
            disabled={loading}
            onChange={(v) => set("knowledge_collection_id", v || null)}
            options={[
              { value: "", label: "No files" },
              ...(current && !(collections ?? []).some((c) => c.id === current) ? [{ value: current, label: "Current collection" }] : []),
              ...(collections ?? []).map((c) => ({ value: c.id, label: `${c.name} (${fileCount(c.book_count)})` })),
            ]}
          />
        </Field>
        {loading && <p className="text-xs text-ink-muted">Loading collections…</p>}
        {loadError && (
          <p role="alert" className="text-xs text-danger">
            Could not load the collections. {loadError}{" "}
            <button type="button" onClick={load} className="font-medium underline underline-offset-2">Retry</button>
          </p>
        )}
        {collections && collections.length === 0 && (
          <p className="text-xs text-ink-muted">
            No collections yet.{" "}
            <Link href="/dashboard/agents/collections" className="font-medium text-primary underline underline-offset-2">Create one</Link>
          </p>
        )}
      </div>

      {current && (
        <label className="flex cursor-pointer items-start gap-2 text-sm font-medium text-ink">
          <input
            type="checkbox"
            id="full_main_resource"
            checked={draft.full_main_resource ?? false}
            onChange={(e) => set("full_main_resource", e.target.checked)}
            className="mt-1 h-3.5 w-3.5 accent-primary"
          />
          <span>
            Send the main resource whole
            <span className="mt-0.5 block text-xs font-normal text-ink-muted">
              Every real question gets your whole main file (up to 40,000 characters), plus the best pieces of the other
              files. For a short rule book that holds the steps for every topic. Greetings still get nothing. Costs more per reply.
            </span>
          </span>
        </label>
      )}

      <div className="space-y-2">
        <span id="own_reasoning-label" className="block text-sm font-medium text-ink">
          When your files don&apos;t cover a question
        </span>
        <SegmentedControl
          id="own_reasoning"
          aria-labelledby="own_reasoning-label"
          value={answerModeOf(draft)}
          onChange={(v) => set("own_reasoning", v === "mixed")}
          options={ANSWER_MODE_OPTIONS}
        />
        <AnswerModeTable mode={answerModeOf(draft)} />
        {errors.own_reasoning && <p role="alert" className="text-xs text-danger">{errors.own_reasoning}</p>}
      </div>

      {answerModeOf(draft) === "strict" && (
        <Field
          id="handoff_line"
          label="What it says when it hands off"
          hint="Your own words, e.g. who to ask. Leave empty to use the line shown."
          error={errors.handoff_line}
        >
          <input
            id="handoff_line"
            value={handoffLineOf(draft)}
            maxLength={300}
            placeholder={genericHandoff(draft.language)}
            onChange={(e) => set("handoff_line", e.target.value)}
            className={INPUT}
            {...invalid(errors, "handoff_line")}
          />
        </Field>
      )}
    </div>
  );
}
