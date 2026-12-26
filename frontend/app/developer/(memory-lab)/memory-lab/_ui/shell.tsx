"use client";
// Title, tenant and run pickers, and the tabs. The address holds the whole selection, so a link reopens the same view.
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useTransition, type ReactNode } from "react";
import { PROVENANCE_HELP, PROVENANCE_LABEL } from "@/lib/memory-lab/labels";
import { modelLabel } from "@/lib/memory-lab/registry";
import type { LabPage } from "../open";
import { LAB_HOME, LAB_SECTIONS, labHref, type LabSlug } from "../sections";
import { ChatSourceBadge, Note, ProvenanceBadge, SelectField } from "./ui";

export type LabView = Pick<LabPage, "data" | "run" | "other" | "metrics" | "runMissing" | "params">;

/** Changes the address, keeping what is there. null removes a value. */
export function useLabNav(params: Record<string, string>) {
  const router = useRouter();
  const pathname = usePathname();
  const [pending, start] = useTransition();
  return {
    pending,
    /** Another section, same client and run. */
    open(slug: LabSlug, more: Record<string, string> = {}) {
      router.push(labHref(slug, { tenant: params.tenant, run: params.run, ...more }));
    },
    set(next: Record<string, string | null>) {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries({ ...params, ...next })) if (v) q.set(k, v);
      start(() => router.replace(`${pathname}?${q}`, { scroll: false }));
    },
  };
}

function runOptions(view: LabView) {
  return view.data.runs.map((r) => ({ value: r.id, label: `${r.name} · ${PROVENANCE_LABEL[r.provenance]}` }));
}

export function LabShell({ view, slug, intro, showRun = true, children }: {
  view: LabView; slug: LabSlug; intro: string; showRun?: boolean; children: ReactNode;
}) {
  const { data, run, params } = view;
  const nav = useLabNav(params);
  const router = useRouter();
  const current = useRef<HTMLAnchorElement>(null);
  useEffect(() => { current.current?.scrollIntoView({ block: "nearest", inline: "center" }); }, [slug]);
  const label = LAB_SECTIONS.find((s) => s.slug === slug)!.label;

  return (
    <div className="mx-auto max-w-[1500px] px-4 py-5 lg:px-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <p className="text-xs font-semibold uppercase tracking-widest text-primary">Memory Lab</p>
          <h1 className="font-heading text-2xl font-bold text-ink">{label}</h1>
          <p className="mt-1 max-w-2xl text-sm text-ink-secondary">{intro}</p>
        </div>
        <div className="flex w-full flex-wrap gap-3 sm:w-auto">
          <SelectField
            label="Client" value={data.tenant.id} className="w-full sm:w-44"
            // A new client starts clean: another client's run or conversation never carries over.
            onChange={(tenant) => router.push(labHref(slug, { tenant }))}
            options={data.tenants.map((t) => ({ value: t.id, label: t.name }))}
          />
          {showRun && run && (
            <SelectField
              label="Test run" value={run.id} className="w-full sm:w-80"
              onChange={(id) => nav.set({ run: id, case: null, message: null, other: null, stage: null, memory: null, op: null, kind: null, state: null })}
              options={runOptions(view)}
            />
          )}
        </div>
      </div>

      <nav aria-label="Memory Lab" className="mt-4 flex gap-x-1 overflow-x-auto border-b border-border lg:flex-wrap">
        {LAB_SECTIONS.map((s) => (
          <Link
            key={s.slug} ref={s.slug === slug ? current : undefined}
            href={labHref(s.slug, { tenant: data.tenant.id, run: run?.id })}
            aria-current={s.slug === slug ? "page" : undefined}
            className={`shrink-0 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              s.slug === slug ? "border-primary text-primary" : "border-transparent text-ink-secondary hover:text-ink"
            }`}
          >
            {s.label}
          </Link>
        ))}
      </nav>

      <div className="mt-4 space-y-3">
        {view.runMissing && <Note tone="warn">That run does not exist for {data.tenant.name}, so another run is shown.</Note>}
        {data.notices.length > 0 && (
          <details className="text-sm text-ink-secondary">
            <summary className="cursor-pointer font-medium">{data.notices.length} notes about the imported files</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">{data.notices.map((n) => <li key={n}>{n}</li>)}</ul>
          </details>
        )}
        {showRun && run && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-ink-secondary">
            <ProvenanceBadge provenance={run.provenance} />
            <span>{PROVENANCE_HELP[run.provenance]}</span>
            <span className="flex flex-wrap items-center gap-1">
              Chats from: {Array.from(new Set(data.cases.filter((c) => c.runId === run.id).map((c) => c.chatSource)))
                .map((s) => <ChatSourceBadge key={s ?? "none"} source={s} />)}
            </span>
            <span className="text-ink-muted">Writer: {modelLabel(run.writerModel)}. Reply: {modelLabel(run.replyModel)}.</span>
          </div>
        )}
        {showRun && run && run.status !== "completed" && (
          <Note tone="bad" title={run.status === "blocked" ? "This run was blocked" : "This run did not finish"}>{run.statusReason}</Note>
        )}
      </div>

      <div className={`mt-4 ${nav.pending ? "opacity-60" : ""}`} aria-busy={nav.pending}>
        {showRun && !run ? <Note>No test runs for {data.tenant.name} yet.</Note> : children}
      </div>
    </div>
  );
}

export { LAB_HOME, labHref };
