"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  FIXED_EMBEDDING_DIMS,
  FIXED_EMBEDDING_MODEL,
  agentConfigApi,
  agentCreateReadiness,
  agentPickerOptions,
  createRefusalMessage,
  suggestedPresetForLanguage,
  type CatalogPayload,
  type PresetEntry,
} from "@/lib/agentConfigApi";
import { companionsApi } from "@/lib/api";
import { LANGUAGES } from "@/components/agents/characterForm";
import { EMPTY_PICKS, createOnce, pickForRefusal, pickerSelectOptions, presetPicks, type Picks } from "@/components/agents/createAgent";
import { KbDialog } from "@/components/agents/KbDialog";
import { BTN_PRIMARY, BTN_SECONDARY, ErrorNote, Field, INPUT, LoadingRows } from "@/components/agents/ui";
import { Select } from "@/components/ui/Select";

export type CatalogLoad =
  | { status: "loading" }
  | { status: "failed" }
  | { status: "ready"; catalog: CatalogPayload };

type PickErrors = Partial<Record<keyof Picks, string>>;

export function createBlocked(name: string, picks: Picks): boolean {
  return !name.trim() || !agentCreateReadiness(picks).canCreate;
}

const PICKERS = [
  { key: "memory_engine_id", list: "engines", label: "Memory engine", placeholder: "Choose a memory engine" },
  { key: "memory_writer_model_id", list: "writers", label: "Memory writer", placeholder: "Choose a memory writer" },
  { key: "reply_model_id", list: "replyModels", label: "Reply model", placeholder: "Choose a reply model" },
] as const;

export function CreateAgentFields({
  name,
  language,
  picks,
  load,
  errors,
  error,
  onName,
  onLanguage,
  onPick,
  onPreset,
  onRetry,
}: {
  name: string;
  language: string;
  picks: Picks;
  load: CatalogLoad;
  errors: PickErrors;
  error?: string;
  onName: (value: string) => void;
  onLanguage: (value: string) => void;
  onPick: (key: keyof Picks, value: string) => void;
  onPreset: (preset: PresetEntry) => void;
  onRetry: () => void;
}) {
  const catalog = load.status === "ready" ? load.catalog : null;
  const lists = catalog ? agentPickerOptions(catalog) : null;
  const nothingAllowed = lists ? PICKERS.some((p) => lists[p.list].length === 0) : false;
  const suggestedId = catalog ? suggestedPresetForLanguage(language, catalog) : null;
  const suggested = catalog?.presets.find((p) => p.id === suggestedId);
  const readiness = agentCreateReadiness(picks);

  return (
    <div className="space-y-4">
      <Field id="new-agent-name" label="Name">
        <input id="new-agent-name" data-autofocus value={name} onChange={(e) => onName(e.target.value)} className={INPUT} />
      </Field>
      <Field id="new-agent-language" label="Language">
        <Select id="new-agent-language" aria-labelledby="new-agent-language-label" value={language} onChange={onLanguage} options={LANGUAGES} />
      </Field>

      {load.status === "loading" && <LoadingRows />}
      {load.status === "failed" && <ErrorNote message="Could not load your model choices." onRetry={onRetry} />}
      {nothingAllowed && (
        <p role="status" className="rounded-xl border border-border-subtle bg-surface-mid px-3 py-2 text-sm text-ink-secondary">
          No models are turned on for your business yet. Ask Anril to turn them on.
        </p>
      )}

      {lists && !nothingAllowed && (
        <>
          {suggested && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border-subtle px-3 py-2">
              <p className="text-sm text-ink-secondary">Suggested: {suggested.label}</p>
              <button type="button" onClick={() => onPreset(suggested)} className={BTN_SECONDARY}>
                Use {suggested.label}
              </button>
            </div>
          )}
          {PICKERS.map((p) => (
            <Field key={p.key} id={`new-${p.key}`} label={p.label} error={errors[p.key]}>
              <Select
                id={`new-${p.key}`}
                aria-labelledby={`new-${p.key}-label`}
                placeholder={p.placeholder}
                value={picks[p.key]}
                onChange={(v) => onPick(p.key, v)}
                options={pickerSelectOptions(lists[p.list])}
              />
            </Field>
          ))}
          <p className="text-xs text-ink-secondary">
            Embedding: <span className="font-mono">{catalog?.embedding.model_id ?? FIXED_EMBEDDING_MODEL}</span>,{" "}
            {catalog?.embedding.dimensions ?? FIXED_EMBEDDING_DIMS} dims. Fixed for every agent.
          </p>
          {readiness.message && (
            <p role="status" className="text-sm text-ink-secondary">
              {readiness.message}
            </p>
          )}
        </>
      )}
      {error && <ErrorNote message={error} />}
    </div>
  );
}

/** Shown when the server says a new agent needs a memory engine, memory writer and reply model. */
export function CreateAgentDialog({
  initialName,
  onClose,
  onCreated,
}: {
  initialName: string;
  onClose: () => void;
  onCreated: (id: string) => void;
}) {
  const [name, setName] = useState(initialName);
  const [language, setLanguage] = useState("ta-en");
  const [picks, setPicks] = useState<Picks>(EMPTY_PICKS);
  const [load, setLoad] = useState<CatalogLoad>({ status: "loading" });
  const [errors, setErrors] = useState<PickErrors>({});
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const lock = useRef(false);

  const loadCatalog = useCallback(() => {
    setLoad({ status: "loading" });
    agentConfigApi
      .getCatalog()
      .then((catalog) => setLoad({ status: "ready", catalog }))
      .catch(() => setLoad({ status: "failed" }));
  }, []);
  useEffect(loadCatalog, [loadCatalog]);

  const submit = () => {
    if (load.status !== "ready" || createBlocked(name, picks)) return;
    void createOnce(lock, async () => {
      setSaving(true);
      setErrors({});
      setError("");
      try {
        const made = await companionsApi.create({ name: name.trim(), status: "draft", language, ...picks });
        onCreated(made.id);
      } catch (e) {
        const { detail, message } = e as Error & { detail?: unknown };
        const field = pickForRefusal(detail);
        if (field) setErrors({ [field]: createRefusalMessage(detail) });
        else setError(detail ? createRefusalMessage(detail) : message || createRefusalMessage(detail));
        setSaving(false);
      }
    });
  };

  return (
    <KbDialog
      open
      title="New character"
      onClose={() => {
        if (!lock.current) onClose();
      }}
      footer={
        <>
          <button type="button" onClick={onClose} disabled={saving} className={BTN_SECONDARY}>
            Cancel
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={saving || load.status !== "ready" || createBlocked(name, picks)}
            className={BTN_PRIMARY}
          >
            {saving ? "Creating…" : "Create"}
          </button>
        </>
      }
    >
      <CreateAgentFields
        name={name}
        language={language}
        picks={picks}
        load={load}
        errors={errors}
        error={error}
        onName={setName}
        onLanguage={setLanguage}
        onPick={(key, value) => {
          setPicks((p) => ({ ...p, [key]: value }));
          setErrors((e) => ({ ...e, [key]: undefined }));
        }}
        onPreset={(preset) => {
          if (load.status !== "ready") return;
          setPicks((p) => presetPicks(preset, agentPickerOptions(load.catalog), p));
          setErrors({});
        }}
        onRetry={loadCatalog}
      />
    </KbDialog>
  );
}
