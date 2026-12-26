"use client";
// Opens a result file from this computer. It is read in the browser and nothing is uploaded or saved.
import { useState } from "react";
import { FolderOpen, X } from "lucide-react";
import { FORMATS, MAX_IMPORT_BYTES, parseArtifact } from "@/lib/memory-lab/adapters";
import type { EvalCase, EvalRun, SpendOperation, Tenant } from "@/lib/memory-lab/contract";
import { Note, Panel, buttonClass } from "../_ui/ui";

export interface Imported {
  fileName: string;
  format: string;
  notes: string[];
  /** Only runs, cases and spending of the current client. */
  runs: EvalRun[];
  cases: EvalCase[];
  operations: SpendOperation[];
  hidden: number;
  /** Runs the file holds, for any client. */
  found: number;
}

export function ImportPanel({ tenant, imported, onChange }: {
  tenant: Tenant; imported: Imported | null; onChange: (next: Imported | null) => void;
}) {
  const [errors, setErrors] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function open(file: File) {
    setErrors([]);
    onChange(null);
    if (file.size > MAX_IMPORT_BYTES) {
      setErrors([`file: larger than ${MAX_IMPORT_BYTES} bytes`]);
      return;
    }
    setBusy(true);
    try {
      const result = parseArtifact(await file.text(), {
        fileName: file.name, path: file.name, sha256: null, kind: "local_import",
        defaultScope: { tenantId: tenant.id, agentId: null },
      });
      if (!result.ok) {
        setErrors(result.errors);
        return;
      }
      const cases = result.cases.filter((c) => c.scope.tenantId === tenant.id);
      onChange({
        fileName: file.name, format: result.format, notes: result.notes, cases,
        runs: result.runs.filter((r) => cases.some((c) => c.runId === r.id)),
        operations: result.operations.filter((o) => o.scope.tenantId === tenant.id),
        hidden: result.cases.length - cases.length, found: result.runs.length,
      });
    } catch {
      setErrors(["file: could not be read"]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Open a result file" note="From your computer. It is read in this browser only: nothing is uploaded or saved.">
      <div className="space-y-2 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <label className={`${buttonClass} cursor-pointer focus-within:ring-2 focus-within:ring-primary`}>
            <FolderOpen size={14} aria-hidden /> Choose a .json or .csv file
            <input
              type="file" accept=".json,.csv" className="sr-only" disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void open(file);
              }}
            />
          </label>
          {imported && (
            <button type="button" className={buttonClass} onClick={() => onChange(null)}>
              <X size={14} aria-hidden /> Close the opened file
            </button>
          )}
          {busy && <span role="status">Reading the file.</span>}
        </div>
        <p className="text-ink-muted">Records that name no client are shown under {tenant.name}.</p>
        {errors.length > 0 && (
          <Note tone="bad" title="The file was not opened">
            <ul className="list-disc pl-5">{errors.map((e, i) => <li key={i} className="break-words">{e}</li>)}</ul>
          </Note>
        )}
        {imported && (
          <Note tone="warn" title="Opened from your computer, not saved">
            <p className="break-words">{imported.fileName}. Format {imported.format}. {imported.found} runs found, {imported.runs.length} with conversations for {tenant.name}.</p>
            {imported.hidden > 0 && <p>{imported.hidden} cases are hidden because they belong to another client.</p>}
            {imported.runs.length === 0 && (
              <p>There are no conversations to show for this client. Some formats, such as spending ledgers, hold none.</p>
            )}
            {imported.notes.length > 0 && <ul className="list-disc pl-5">{imported.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
          </Note>
        )}
        <details>
          <summary className="cursor-pointer font-medium text-ink">Supported formats ({FORMATS.length})</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-ink-secondary">
            {FORMATS.map((f) => <li key={`${f.id}@${f.version}`}>{f.label} ({f.id}, version {f.version})</li>)}
          </ul>
        </details>
      </div>
    </Panel>
  );
}
