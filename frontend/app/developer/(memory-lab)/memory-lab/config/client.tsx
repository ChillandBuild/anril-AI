"use client";
// Memory settings as drafts in this browser. No control here reaches a server or changes a client.
import { useEffect, useState, type ChangeEvent, type ReactNode } from "react";
import { draftEngines, newDraft, draftErrors, draftWarnings, exportDraft, importDraft, type ConfigDraft } from "@/lib/memory-lab/config-draft";
import { deleteDraft, diffDrafts, freeName, loadDrafts, saveDraft, unsavable, type DraftStorage } from "@/lib/memory-lab/draft-store";
import { ENGINE_LABEL } from "@/lib/memory-lab/labels";
import { REGISTRY, modelLabel } from "@/lib/memory-lab/registry";
import { LabShell, type LabView } from "../_ui/shell";
import { Note, Panel, SelectField, buttonClass, inputClass } from "../_ui/ui";
import { Architecture } from "./architecture";

// Each call reaches for window.localStorage itself, so a browser that blocks it fails inside the store's own catch.
const storage: DraftStorage = {
  getItem: (k) => window.localStorage.getItem(k),
  setItem: (k, v) => window.localStorage.setItem(k, v),
};

type WriterView = "one" | "two" | "three";
const viewOf = (d: ConfigDraft): WriterView =>
  d.writerMode === "single" ? "one" : d.specialisedWriters.semantic === d.specialisedWriters.episodic ? "two" : "three";

const writerOptions = REGISTRY.writers.filter((m) => m.enabled).map((m) => ({ value: m.id, label: m.label }));
const replyOptions = REGISTRY.replyModels.filter((m) => m.enabled).map((m) => ({ value: m.id, label: m.label }));

const FIELD_LABEL: Record<string, string> = {
  engine: "Engine", replyModel: "Reply model", writerMode: "Writer mode", writerModel: "Single writer",
  "specialisedWriters.semantic": "Facts writer", "specialisedWriters.episodic": "Events writer",
  "specialisedWriters.procedural": "Instructions writer", extractionMode: "Extraction timing", batchSize: "Batch size",
  inactivitySeconds: "Quiet time (s)", maxWaitSeconds: "Longest wait (s)", nativeWriterModel: "Mem0 extraction model",
  advisoryClassification: "Advisory classification",
};
const shown = (field: string, value: string) =>
  field === "engine" ? ENGINE_LABEL[value as ConfigDraft["engine"]]
  : /model|writers\./i.test(field) ? modelLabel(value)
  : value === "true" ? "On" : value === "false" ? "Off" : value;

export function ConfigClient({ view }: { view: LabView }) {
  return (
    <LabShell view={view} slug="config" showRun={false} intro="Try out memory settings as drafts and see the path a message would take.">
      {/* Keyed by client: an open draft never follows you to another client. */}
      <Editor key={view.data.tenant.id} tenantId={view.data.tenant.id} tenantName={view.data.tenant.name} />
    </LabShell>
  );
}

function NumberField({ label, value, onChange }: { label: string; value: number; onChange: (v: number) => void }) {
  const [text, setText] = useState(String(value));
  useEffect(() => { setText((t) => (Number(t) === value ? t : String(value))); }, [value]);
  return (
    <label className="flex min-w-0 flex-col gap-1 text-xs font-medium text-ink-secondary">
      {label}
      <input
        type="text" inputMode="numeric" value={text} className={`${inputClass} w-full font-normal`}
        // An empty or unreadable box counts as 0, which the checks then refuse; never NaN, which cannot be saved.
        onChange={(e) => { setText(e.target.value); const n = Number(e.target.value); onChange(Number.isFinite(n) ? n : 0); }}
      />
    </label>
  );
}

function Editor({ tenantId, tenantName }: { tenantId: string; tenantName: string }) {
  const [drafts, setDrafts] = useState<ConfigDraft[]>([]);
  const [problems, setProblems] = useState<string[]>([]);
  const [draft, setDraft] = useState<ConfigDraft>(() => newDraft());
  const [writerView, setWriterView] = useState<WriterView>("one");
  const [savedName, setSavedName] = useState<string | null>(null);
  const [message, setMessage] = useState<{ bad: boolean; text: string } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [importErrors, setImportErrors] = useState<string[]>([]);

  const reload = () => {
    const r = loadDrafts(storage, tenantId);
    setDrafts(r.drafts);
    setProblems(r.problems);
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, [tenantId]);

  const open = (d: ConfigDraft, saved: string | null) => {
    setDraft(d);
    setWriterView(viewOf(d));
    setSavedName(saved);
    setMessage(null);
    setConfirming(false);
    setImportErrors([]);
  };
  const change = (next: Partial<ConfigDraft>) => { setDraft((d) => ({ ...d, ...next })); setMessage(null); };
  const writerFor = (parts: Partial<ConfigDraft["specialisedWriters"]>) =>
    change({ specialisedWriters: { ...draft.specialisedWriters, ...parts } });
  const chooseWriters = (v: WriterView) => {
    setWriterView(v);
    if (v === "one") change({ writerMode: "single" });
    else if (v === "three") change({ writerMode: "specialised" });
    else change({ writerMode: "specialised", specialisedWriters: { ...draft.specialisedWriters, episodic: draft.specialisedWriters.semantic } });
  };

  const rules = draftErrors(draft);
  const errors = rules.length ? rules : unsavable(draft);
  const names = drafts.map((d) => d.name);
  const stored = drafts.find((d) => d.name === savedName);
  const dirty = !stored || exportDraft(stored) !== exportDraft(draft);

  const finish = (error: string | null, done: string) => {
    setMessage({ bad: Boolean(error), text: error ?? done });
    reload();
    return !error;
  };
  const save = () => { if (finish(saveDraft(storage, tenantId, draft, savedName), "Saved in this browser.")) setSavedName(draft.name); };
  const duplicate = () => {
    const copy = { ...draft, name: freeName(`${draft.name} copy`, names) };
    if (finish(saveDraft(storage, tenantId, copy, null), `Saved a copy as "${copy.name}".`)) { setDraft(copy); setSavedName(copy.name); }
  };
  const rename = () => {
    if (!stored) return;
    if (finish(saveDraft(storage, tenantId, { ...stored, name: draft.name }, stored.name), "Renamed. Other changes are not saved yet.")) setSavedName(draft.name);
  };
  const remove = () => {
    if (savedName === null) return;
    if (finish(deleteDraft(storage, tenantId, savedName), `Deleted "${savedName}". The form still shows its settings.`)) setSavedName(null);
    setConfirming(false);
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([exportDraft(draft)], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `memory-draft-${draft.name.replace(/[\\/:*?"<>|\s]+/g, "-")}.json`;
    a.click();
    // Later, so the browser has started the download before the address goes away.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const upload = async (e: ChangeEvent<HTMLInputElement>) => {
    const input = e.target;
    const file = input.files?.[0];
    if (!file) return;
    let text: string;
    try { text = file.size > 80_000 ? " ".repeat(20_001) : await file.text(); } catch { setImportErrors(["The file could not be read."]); return; }
    input.value = "";
    const r = importDraft(text);
    if (!r.ok) { setImportErrors(r.errors); return; }
    open({ ...r.draft, name: freeName(r.draft.name, names) }, null);
    setMessage({ bad: false, text: "Imported into the form. It is not saved yet." });
  };

  const isMem0 = draft.engine === "mem0_oss";
  const warnings = draftWarnings(draft);
  const hidden = (text: string) => <p className="text-sm text-ink-muted">{text}</p>;
  const group = (title: string, children: ReactNode) => (
    <fieldset className="min-w-0 space-y-3">
      <legend className="text-sm font-semibold text-ink">{title}</legend>
      {children}
    </fieldset>
  );

  return (
    <div className="space-y-4">
      <Note title="Drafts stay in this browser. Nothing here changes a client's settings.">
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button type="button" disabled className={buttonClass}>Apply to client</button>
          <span>Waiting for the runtime connection.</span>
        </div>
      </Note>
      {problems.map((p) => <Note key={p} tone="warn">{p}</Note>)}

      <Panel title={`Saved drafts for ${tenantName}`} action={<button type="button" className={buttonClass} onClick={() => open(newDraft(), null)}>New draft</button>}>
        {drafts.length === 0 ? <p className="text-sm text-ink-muted">No saved drafts yet.</p> : (
          <ul className="flex flex-wrap gap-2">
            {drafts.map((d) => (
              <li key={d.name}>
                <button type="button" aria-pressed={d.name === savedName} onClick={() => open(d, d.name)}
                  className={`${buttonClass} ${d.name === savedName ? "border-primary bg-primary-light" : ""}`}>
                  {d.name} <span className="text-xs text-ink-muted">{ENGINE_LABEL[d.engine]}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <label className="mt-3 flex flex-col gap-1 text-xs font-medium text-ink-secondary">
          Import a draft file
          <input type="file" accept="application/json,.json" onChange={upload} className="max-w-full text-sm" />
        </label>
        {importErrors.length > 0 && (
          <div className="mt-2">
            <Note tone="bad" title="The file was not imported">
              <ul className="list-disc pl-5">{importErrors.map((e) => <li key={e} className="break-words">{e}</li>)}</ul>
            </Note>
          </div>
        )}
      </Panel>

      <Panel title="Draft" note={dirty ? "Has changes that are not saved." : "Saved."}>
        <div className="grid gap-5 md:grid-cols-2">
          {group("General", <>
            <label className="flex flex-col gap-1 text-xs font-medium text-ink-secondary">
              Draft name
              <input type="text" maxLength={80} value={draft.name} onChange={(e) => change({ name: e.target.value })} className={`${inputClass} w-full font-normal`} />
            </label>
            <SelectField label="Engine" value={draft.engine} onChange={(v) => change({ engine: v as ConfigDraft["engine"] })}
              options={draftEngines(draft.engine).map((value) => ({ value, label: ENGINE_LABEL[value] }))} />
            <SelectField label="Reply model" value={draft.replyModel} onChange={(replyModel) => change({ replyModel })} options={replyOptions} />
            <p className="text-sm text-ink-secondary">Embedding: Gemini Embedding 2 ({REGISTRY.embedding.dims} numbers per text). It cannot be changed here.</p>
          </>)}

          {isMem0 ? group("Mem0", <>
            <SelectField label="Extraction model" value={draft.nativeWriterModel} onChange={(nativeWriterModel) => change({ nativeWriterModel })} options={writerOptions} />
            <label className="flex items-center gap-2 text-sm text-ink">
              <input type="checkbox" checked={draft.advisoryClassification} onChange={(e) => change({ advisoryClassification: e.target.checked })} />
              Advisory classification
            </label>
            {hidden("Ninai's writer and timing settings are hidden because Mem0 does not use them. Their values are kept.")}
          </>) : group("Ninai", <>
            <SelectField label="Writer mode" value={writerView} onChange={(v) => chooseWriters(v as WriterView)} options={[
              { value: "one", label: "Single writer" },
              { value: "two", label: "One for facts and events, one for instructions" },
              { value: "three", label: "Three writers" },
            ]} />
            {writerView === "one" && <SelectField label="Memory writer" value={draft.writerModel} onChange={(writerModel) => change({ writerModel })} options={writerOptions} />}
            {writerView === "two" && <>
              <SelectField label="Writer for facts and events" value={draft.specialisedWriters.semantic} onChange={(m) => writerFor({ semantic: m, episodic: m })} options={writerOptions} />
              <SelectField label="Writer for instructions" value={draft.specialisedWriters.procedural} onChange={(procedural) => writerFor({ procedural })} options={writerOptions} />
            </>}
            {writerView === "three" && <>
              <SelectField label="Writer for facts and preferences" value={draft.specialisedWriters.semantic} onChange={(semantic) => writerFor({ semantic })} options={writerOptions} />
              <SelectField label="Writer for events and plans" value={draft.specialisedWriters.episodic} onChange={(episodic) => writerFor({ episodic })} options={writerOptions} />
              <SelectField label="Writer for how to talk to them" value={draft.specialisedWriters.procedural} onChange={(procedural) => writerFor({ procedural })} options={writerOptions} />
            </>}
            <SelectField label="Extraction timing" value={draft.extractionMode} onChange={(v) => change({ extractionMode: v as ConfigDraft["extractionMode"] })} options={[
              { value: "single", label: "Single: each message" }, { value: "batch", label: "Batch" }, { value: "hybrid", label: "Hybrid" },
            ]} />
            {draft.extractionMode === "single" ? hidden("Batch size and waiting times are hidden because single timing does not use them. Their values are kept.") : (
              <div key={savedName ?? ""} className="grid gap-3 sm:grid-cols-3">
                <NumberField label="Batch size" value={draft.batchSize} onChange={(batchSize) => change({ batchSize })} />
                <NumberField label="Quiet time (seconds)" value={draft.inactivitySeconds} onChange={(inactivitySeconds) => change({ inactivitySeconds })} />
                <NumberField label="Longest wait (seconds)" value={draft.maxWaitSeconds} onChange={(maxWaitSeconds) => change({ maxWaitSeconds })} />
              </div>
            )}
            {hidden("Mem0's settings are hidden because Ninai does not use them. Their values are kept.")}
          </>)}
        </div>

        <div className="mt-4 space-y-2" aria-live="polite">
          {errors.length > 0 && (
            <Note tone="bad" title="This draft cannot be saved or exported yet">
              <ul className="list-disc pl-5">{errors.map((e) => <li key={e}>{e}</li>)}</ul>
            </Note>
          )}
          {warnings.map((w) => <Note key={w} tone="warn">{w}</Note>)}
          <div className="flex flex-wrap gap-2">
            <button type="button" className={buttonClass} disabled={errors.length > 0} onClick={save}>Save</button>
            <button type="button" className={buttonClass} disabled={errors.length > 0} onClick={duplicate}>Duplicate</button>
            <button type="button" className={buttonClass} disabled={!stored || !draft.name.trim() || draft.name === savedName} onClick={rename}>Rename</button>
            <button type="button" className={buttonClass} disabled={!stored} onClick={() => setConfirming(true)}>Delete</button>
            <button type="button" className={buttonClass} disabled={errors.length > 0} onClick={download}>Export</button>
          </div>
          <p className="text-xs text-ink-muted">Rename works on a saved draft after you type a new name. Delete works on a saved draft.</p>
          {confirming && stored && (
            <Note tone="warn" title={`Delete "${stored.name}" from this browser? This cannot be undone.`}>
              <div className="mt-2 flex gap-2">
                <button type="button" className={buttonClass} onClick={remove}>Yes, delete</button>
                <button type="button" className={buttonClass} onClick={() => setConfirming(false)}>Keep it</button>
              </div>
            </Note>
          )}
          {message && <Note tone={message.bad ? "bad" : "info"}>{message.text}</Note>}
        </div>
      </Panel>

      <Panel title="Path of one message" note="Drawn from the draft above. It is a picture of the settings, not of anything running.">
        <Architecture draft={draft} />
      </Panel>

      <Compare drafts={drafts} />
    </div>
  );
}

function Compare({ drafts }: { drafts: ConfigDraft[] }) {
  const [first, setFirst] = useState("");
  const [second, setSecond] = useState("");
  const a = drafts.find((d) => d.name === first) ?? drafts[0];
  const b = drafts.find((d) => d.name === second) ?? drafts[1];
  const options = drafts.map((d) => ({ value: d.name, label: d.name }));
  const rows = drafts.length >= 2 ? diffDrafts(a, b) : [];

  return (
    <Panel title="Compare two drafts" note="Only the settings that differ are listed, including ones the engine does not use.">
      {drafts.length < 2 ? <p className="text-sm text-ink-muted">Save at least two drafts to compare them.</p> : (
        <>
          <div className="mb-3 flex flex-wrap gap-3">
            <SelectField label="First draft" value={a.name} onChange={setFirst} options={options} />
            <SelectField label="Second draft" value={b.name} onChange={setSecond} options={options} />
          </div>
          {rows.length === 0 ? <p className="text-sm text-ink-muted">These two have the same settings.</p> : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[28rem] text-sm">
                <thead>
                  <tr>{["Setting", a.name, b.name].map((h, i) => <th key={i} scope="col" className="px-2 py-1.5 text-left text-xs font-semibold text-ink-secondary">{h}</th>)}</tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.field} className="border-t border-border">
                      <th scope="row" className="px-2 py-1.5 text-left font-medium">{FIELD_LABEL[r.field] ?? r.field}</th>
                      <td className="px-2 py-1.5">{shown(r.field, r.a)}</td>
                      <td className="px-2 py-1.5">{shown(r.field, r.b)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Panel>
  );
}
