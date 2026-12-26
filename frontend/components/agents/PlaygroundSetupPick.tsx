"use client";
import { Select } from "@/components/ui/Select";
import { newAgentPresets, suggestedPresetForLanguage } from "@/lib/agentConfigApi";
import type { LiveSetup, SetupSide } from "@/lib/playgroundSetupsApi";
import { pickerSelectOptions } from "@/components/agents/createAgent";
import { BTN_SECONDARY, CARD, formatDate } from "@/components/agents/ui";
import {
  TESTING_ONLY,
  differsFromLive,
  engineName,
  fallbackName,
  modelName,
  presetDraft,
  type Draft,
} from "@/components/agents/playgroundSetups";
import { sidesOf, type SetupsStore, type Snapshot } from "@/components/agents/playgroundSetupsStore";
import { cn } from "@/lib/utils";

export const SMALL = cn(BTN_SECONDARY, "min-h-8 px-3 text-[12.5px]");

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5 py-1">
      <dt className="text-ink-secondary">{label}</dt>
      <dd className="min-w-0 break-words text-right font-medium text-ink">{value}</dd>
    </div>
  );
}

/** What customers get today. Read only. */
export function LivePanel({ snap, live }: { snap: Snapshot; live: LiveSetup }) {
  const { catalog } = snap;
  return (
    <section aria-label="Live agent" className={cn(CARD, "bg-surface-mid max-md:p-3")}>
      <h3 className="text-sm font-semibold text-ink">Live agent</h3>
      <p className="mb-2 text-xs text-ink-secondary">What customers get now. You can only read this here.</p>
      <dl className="text-[13px]">
        <Row label="Memory engine" value={engineName(catalog, live.engine)} />
        <Row label="Memory writer" value={modelName(catalog, live.writer_model_id)} />
        <Row label="Reply model" value={modelName(catalog, live.reply_model_id)} />
        <Row label="Embedding (fixed)" value={modelName(catalog, live.embedding)} />
        <Row label="Fallback" value={fallbackName(catalog, live.reply_fallback_chain)} />
        <Row label="Version" value={live.config_version} />
        <Row label="Last changed" value={live.updated_at ? formatDate(live.updated_at) : "Not known"} />
      </dl>
    </section>
  );
}

function Pick({ id, label, value, onChange, options, disabled }: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: React.ComponentProps<typeof Select>["options"];
  disabled?: boolean;
}) {
  return (
    <div className="space-y-1">
      <label id={`${id}-label`} htmlFor={id} className="block text-xs font-medium text-ink-secondary">{label}</label>
      <Select id={id} aria-labelledby={`${id}-label`} value={value} onChange={onChange} options={options} placeholder="Not chosen" disabled={disabled} className="w-full" />
    </div>
  );
}

const CHAIN = "|";

function SideBoxes({ store, snap, side, title, language }: { store: SetupsStore; snap: Snapshot; side: SetupSide; title: string; language: string }) {
  const { catalog, lists, drafts, allowFallbacks } = snap;
  const d = drafts[side];
  const set = (change: Partial<Draft>) => store.setDraft(side, { ...d, ...change });
  const id = (name: string) => `test-${side}-${name}`;
  const presets = catalog ? newAgentPresets(catalog).filter((p) => p.reply_model_id) : []; // "Custom" suggests nothing
  const suggested = catalog ? suggestedPresetForLanguage(language, catalog) : null;

  const chain = d.fallback === null ? "" : d.fallback.length ? d.fallback.join(CHAIN) : "none";
  const others = lists.replyModels.filter((o) => o.id !== d.reply_model_id);
  const fallbackOptions = [{ value: "none", label: "None" }, ...pickerSelectOptions(others)];
  if (chain && !fallbackOptions.some((o) => o.value === chain)) {
    fallbackOptions.push({ value: chain, label: fallbackName(catalog, d.fallback ?? []) });
  }

  return (
    <div role="group" aria-label={title} className="min-w-0 space-y-2.5">
      <h4 className="text-[13px] font-semibold text-ink">{title}</h4>
      <Pick id={id("engine")} label="Memory engine" value={d.engine} onChange={(v) => set({ engine: v })} options={pickerSelectOptions(lists.engines)} />
      <Pick id={id("writer")} label="Memory writer" value={d.writer_model_id} onChange={(v) => set({ writer_model_id: v })} options={pickerSelectOptions(lists.writers)} />
      <Pick id={id("reply")} label="Reply model" value={d.reply_model_id} onChange={(v) => set({ reply_model_id: v })} options={pickerSelectOptions(lists.replyModels)} />
      <p className="text-xs text-ink-secondary">
        Embedding (fixed): <span className="font-medium text-ink">{modelName(catalog, snap.live?.embedding ?? "")}</span>
      </p>
      {allowFallbacks && (
        <Pick
          id={id("fallback")}
          label="Fallback reply model"
          value={chain}
          onChange={(v) => set({ fallback: v === "none" ? [] : v.split(CHAIN) })}
          options={fallbackOptions}
        />
      )}
      <div className="flex flex-wrap gap-1.5">
        <button type="button" className={SMALL} onClick={() => store.copyLive(side)}>Copy live settings</button>
        <button type="button" className={SMALL} onClick={() => store.clear(side)}>Clear</button>
      </div>
      {presets.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs text-ink-secondary">
          <span>Suggested presets:</span>
          {presets.map((p) => (
            <button key={p.id} type="button" className={SMALL} onClick={() => catalog && store.setDraft(side, presetDraft(p, lists, d))}>
              {p.label}
              {p.id === suggested ? " (suits this language)" : ""}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** The boxes for the test. Nothing is picked until the owner picks it. */
export function TestPanel({ store, snap, language, children }: { store: SetupsStore; snap: Snapshot; language: string; children?: React.ReactNode }) {
  const { mode, live, drafts, allowFallbacks, session, lists } = snap;
  const sides = sidesOf(mode);
  const testing = !!live && sides.some((s) => differsFromLive(drafts[s], live, allowFallbacks));
  return (
    <section aria-label="Test setup" className={cn(CARD, "border-2 border-dashed border-primary/30 max-md:p-3")}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-ink">Test setup</h3>
        <div role="group" aria-label="How many setups" className="flex flex-wrap gap-1">
          {([["single", "One setup"], ["compare", "Compare A and B"]] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={mode === value}
              disabled={!!session && mode !== value}
              onClick={() => store.setMode(value)}
              className={cn(SMALL, mode === value && "border-primary bg-primary/5 text-primary")}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {session && <p className="mt-1 text-xs text-ink-muted">To switch between one setup and two, press End test.</p>}
      {testing && (
        <p role="status" className="mt-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[12.5px] font-medium text-amber-900">{TESTING_ONLY}</p>
      )}
      {!lists.replyModels.length && <p className="mt-2 text-sm text-ink-secondary">No models are turned on for your business yet. Ask Anril to turn this on.</p>}
      <div className={cn("mt-3 grid gap-4", mode === "compare" && "sm:grid-cols-2")}>
        {sides.map((side) => (
          <SideBoxes key={side} store={store} snap={snap} side={side} language={language} title={side === "s" ? "Models to try" : `Configuration ${side.toUpperCase()}`} />
        ))}
      </div>
      {mode === "compare" && (
        <button type="button" className={cn(SMALL, "mt-2.5")} onClick={store.copyAtoB}>Copy A to B</button>
      )}
      {children}
    </section>
  );
}
