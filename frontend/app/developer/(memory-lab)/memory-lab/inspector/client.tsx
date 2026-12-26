"use client";
import { useState } from "react";
import type { EvalCase, MemoryRecord } from "@/lib/memory-lab/contract";
import { CATEGORY_LABEL, ENGINE_LABEL } from "@/lib/memory-lab/labels";
import { searchMemories, chainOf } from "@/lib/memory-lab/memory-view";
import { MEMORY_STATUS, MemoryLine } from "../_ui/case";
import { LabShell, useLabNav, type LabView } from "../_ui/shell";
import { Note, Panel, SelectField, buttonClass, inputClass } from "../_ui/ui";
import { MemoryDetail } from "./detail";

const ALL = "all";
const unique = (xs: (string | null)[]) => Array.from(new Set(xs.filter((x): x is string => x !== null))).sort();
const opts = (label: string, values: string[], name: (v: string) => string = (v) => v) =>
  [{ value: ALL, label }, ...values.map((v) => ({ value: v, label: name(v) }))];

export function InspectorClient({ view }: { view: LabView }) {
  const nav = useLabNav(view.params);
  const p = view.params;
  const [text, setText] = useState("");
  const cases = view.data.cases.filter((c) => c.runId === view.run?.id);
  const all: { m: MemoryRecord; c: EvalCase }[] = cases.flatMap((c) => (c.memories ?? []).map((m) => ({ m, c })));
  const missing = cases.filter((c) => c.memories === null).length;
  const rows = searchMemories(all, { text, case: p.case, status: p.status, category: p.category, user: p.user, agent: p.agent });
  const picked = all.find((x) => x.m.id === p.memory && (!p.case || x.c.id === p.case)) ?? rows[0] ?? null;
  const agents = view.data.tenant.agents;
  const set = (key: string) => (v: string) => nav.set({ [key]: v === ALL ? null : v, memory: null });

  return (
    <LabShell view={view} slug="inspector" intro="Every memory in this run: where it came from, what replaced it, and when it was used.">
      <div className="space-y-4">
        <Panel>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-6">
            <label className="flex flex-col gap-1 text-xs font-medium text-ink-secondary">Search text
              <input type="search" value={text} onChange={(e) => setText(e.target.value)} className={`${inputClass} font-normal`} />
            </label>
            <SelectField label="Conversation" value={p.case ?? ALL} onChange={set("case")} options={opts("All", cases.map((c) => c.id), (id) => cases.find((c) => c.id === id)!.title)} />
            <SelectField label="Status" value={p.status ?? ALL} onChange={set("status")} options={opts("All", unique(all.map((x) => x.m.status)), (s) => MEMORY_STATUS[s as MemoryRecord["status"]].label)} />
            <SelectField label="Type" value={p.category ?? ALL} onChange={set("category")}
              options={[...opts("All", unique(all.map((x) => x.m.category)), (s) => CATEGORY_LABEL[s as keyof typeof CATEGORY_LABEL]), { value: "none", label: "No type given" }]} />
            <SelectField label="User" value={p.user ?? ALL} onChange={set("user")} options={opts("All", unique(all.map((x) => x.m.userId)))} />
            <SelectField label="Agent" value={p.agent ?? ALL} onChange={set("agent")} options={opts("All", agents.map((a) => a.id), (id) => agents.find((a) => a.id === id)!.name)} />
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-3 text-sm text-ink-secondary">
            <span data-testid="memory-count">{rows.length} of {all.length} memories. Engine: {view.run ? ENGINE_LABEL[view.run.engine] : "none"}.</span>
            <button type="button" className={buttonClass} onClick={() => { setText(""); nav.set({ case: null, status: null, category: null, user: null, agent: null, memory: null }); }}>Clear filters</button>
          </div>
        </Panel>
        {missing > 0 && <Note tone="warn">{missing} of {cases.length} conversations did not record their memories, so none are listed for them.</Note>}
        {all.some((x) => x.m.status === "proposed") && <Note>&quot;Proposed only&quot; means a scripted writer offered it. The file does not say whether it was stored.</Note>}
        {rows.length === 0 ? <Note>{all.length === 0 ? "This run recorded no memories." : "No memory matches these filters."}</Note> : (
          <div className="grid gap-4 lg:grid-cols-[minmax(18rem,26rem)_1fr]">
            <Panel title="Memories">
              <ul className="max-h-[44rem] space-y-1 overflow-y-auto" data-testid="memory-list">
                {rows.map(({ m, c }) => (
                  <li key={`${c.id}/${m.id}`}>
                    <button type="button" aria-pressed={picked?.m === m} onClick={() => nav.set({ memory: m.id, case: p.case ?? null })}
                      className={`w-full rounded-lg border p-2.5 text-left hover:bg-surface-mid ${picked?.m === m ? "border-primary ring-2 ring-primary/30" : "border-border-subtle"}`}>
                      <MemoryLine m={m} /><span className="mt-1 block text-xs text-ink-muted">{c.title}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </Panel>
            {picked && <MemoryDetail m={picked.m} c={picked.c} chain={chainOf(picked.c.memories ?? [], picked.m)} onOpen={(id) => nav.set({ memory: id })} />}
          </div>
        )}
      </div>
    </LabShell>
  );
}
