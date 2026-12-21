"use client";

import { useState } from "react";
import { toast } from "sonner";
import { attendance } from "@/lib/staffAttendance";
import { textOf, useAttendance, useDownload } from "../context";
import { Card, days, Field } from "../parts";

/** Copy last week, and the week to / from Excel. Not while cells are unsaved: those would be overwritten or left out. */
export function RosterExcel({ week, dirty, busy, onCopy, onDone }: {
  week: string;
  dirty: boolean;
  busy: boolean;
  onCopy: () => void;
  onDone: () => Promise<void>;
}) {
  const { office } = useAttendance();
  const { download, busy: downloading } = useDownload();
  const [file, setFile] = useState<File | null>(null);
  const [picker, setPicker] = useState(0); // a new key empties the file box
  const [uploading, setUploading] = useState(false);
  const [problem, setProblem] = useState("");
  const blocked = dirty || busy || uploading;

  const upload = async () => {
    if (!file) return;
    setUploading(true);
    setProblem("");
    try {
      const done = await attendance.upload<{ changed: number }>("roster", file, { week, office });
      toast.success(`Saved from Excel. ${days(done.changed)} changed.`);
      await onDone();
    } catch (e) {
      setProblem(textOf(e, "The file could not be read. Please try again."));
    } finally {
      // the same file, fixed in Excel, has to be picked again: the browser can't read a changed file twice
      setFile(null);
      setPicker((n) => n + 1);
      setUploading(false);
    }
  };

  return (
    <Card title="Copy and Excel" note={dirty ? "Save or undo your changes first." : undefined}>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className="btn-secondary min-h-10" disabled={blocked} onClick={onCopy}>Copy last week</button>
          <span className="text-sm text-ink-muted">Sets this week&apos;s days the same as last week&apos;s.</span>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <button type="button" className="btn-secondary min-h-10" disabled={dirty || downloading}
            onClick={() => void download("roster-template", { week })}>
            {downloading ? "Making the file…" : "This week as Excel"}
          </button>
          <Field label="Excel (.xlsx) or .csv file" className="min-w-0">
            <input key={picker} type="file" accept=".xlsx,.csv" className="input min-h-10" disabled={blocked}
              onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </Field>
          <button type="button" className="btn-primary min-h-10" disabled={!file || blocked} onClick={() => void upload()}>
            {uploading ? "Uploading…" : "Upload"}
          </button>
        </div>
        {problem ? <p className="text-sm text-danger" role="alert">{problem}</p> : null}
        <p className="text-sm text-ink-muted">
          Columns: Name, Phone, then one per day (&quot;Mon {week}&quot; …). Each day: a shift name, Off, or empty = usual. Nothing is saved if a
          line has a problem.
        </p>
      </div>
    </Card>
  );
}
