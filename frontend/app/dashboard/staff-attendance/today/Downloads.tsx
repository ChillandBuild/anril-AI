"use client";

import { useState, type FormEvent } from "react";
import { Download } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { useDownload } from "../context";
import { Card, Field } from "../parts";
import { TeamSelect } from "../filters";
import { TextField } from "../forms";
import type { TodayData } from "./types";

/** The Excel files, for any days. It keeps its own dates: the screen around it refreshes by itself. */
export function Downloads({ data }: { data: TodayData }) {
  const { download, busy } = useDownload();
  const [form, setForm] = useState({ type: data.files[0].value, from: data.files_from, to: data.files_to, team: data.team });
  const change = (changes: Partial<typeof form>) => setForm((old) => ({ ...old, ...changes }));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void download("excel", form);
  };
  return (
    <Card title="Excel downloads" note="Monthly and daily files: up to 62 days at a time.">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <TextField label="From" type="date" className="w-44" value={form.from} onChange={(from) => change({ from })} />
        <TextField label="To" type="date" className="w-44" value={form.to} onChange={(to) => change({ to })} />
        <Field label="File" className="w-full sm:w-80">
          <Select aria-label="File" value={form.type} onChange={(type) => change({ type })} options={data.files} />
        </Field>
        <TeamSelect teams={data.teams} value={form.team} onChange={(team) => change({ team })} name="Team of the file" />
        <button type="submit" className="btn-primary min-h-10" disabled={busy}><Download size={16} aria-hidden /> {busy ? "Making the file" : "Download"}</button>
      </form>
    </Card>
  );
}
