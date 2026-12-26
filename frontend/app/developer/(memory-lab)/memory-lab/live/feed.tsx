"use client";

import { useEffect, useRef, useState } from "react";
import type { IntegrationEvent } from "@/lib/memory-lab/contract";
import { STAGE_LABEL } from "@/lib/memory-lab/labels";
import { answerVerdict, parsePage, type ClientChoice } from "@/lib/memory-lab/live";
import { ist } from "@/lib/memory-lab/time";

const failures: Record<number,string> = {
  401: "Your session expired. Sign in again.",
  403: "You do not have access to this client.",
  404: "Live events are disabled or unavailable for this client.",
  422: "The event request was invalid.",
  502: "The event data failed validation.",
  503: "The event service is unavailable.",
  504: "The event request timed out.",
};
const button = "rounded-lg border border-border bg-white px-4 py-2 text-sm font-medium text-ink hover:bg-slate-50 disabled:opacity-50";
const verdictLabel = {
  correct: "Correct",
  incorrect: "Incorrect",
  inconclusive: "Inconclusive",
  not_evaluated: "Not evaluated",
};

export function LiveFeed({clients}: {clients: ClientChoice[]}) {
  const [selected, select] = useState("");
  const tenant = clients.find(c => c.id === selected);
  return <section className="mx-auto max-w-6xl space-y-6 p-4 text-ink md:p-8">
    <header className="space-y-2">
      <h1 className="font-heading text-3xl font-semibold">Live events</h1>
      <p className="max-w-2xl text-sm text-ink-secondary">Read-only · Updates on request. Operation status shows whether each step ran. Answer correctness comes from a separate evaluation.</p>
    </header>
    {clients.length ? <label className="block text-sm font-medium">Client
      <select className="mt-2 block w-full max-w-sm rounded-lg border border-border bg-white p-2" value={selected} onChange={e => select(e.target.value)}>
        <option value="">Select a client</option>
        {clients.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
      </select>
    </label> : <p>No live clients are configured for your account.</p>}
    {tenant && <TenantFeed key={tenant.id} tenant={tenant.id} />}
  </section>;
}

function TenantFeed({tenant}: {tenant: string}) {
  const active = useRef<AbortController | null>(null);
  const [rows, setRows] = useState<IntegrationEvent[]>([]);
  const [loadedPages, setLoadedPages] = useState(0);
  const [cursor, setCursor] = useState("0");
  const [more, setMore] = useState(false);
  const [state, setState] = useState<"idle"|"loading"|"ready"|"failed">("idle");
  const [error, setError] = useState("");
  useEffect(() => () => active.current?.abort(), []);

  async function load(reload = false) {
    const controller = new AbortController();
    active.current?.abort();
    active.current = controller;
    setState("loading");
    if (reload) setRows([]);

    const pageLimit = reload ? Math.max(1, loadedPages) : 1;
    const nextRows: IntegrationEvent[] = [];
    let nextPageCount = reload ? 0 : loadedPages;
    let after = reload ? "0" : cursor;
    let hasMore = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let status = 503;
    try {
      for (let index = 0; index < pageLimit; index++) {
        status = 503;
        timer = setTimeout(() => controller.abort("timeout"), 15000);
        const query = new URLSearchParams({tenant_id: tenant, after, limit:"100"});
        const res = await fetch("/developer/memory-lab/live/events?" + query, {
          cache:"no-store", signal:controller.signal, redirect:"error",
        });
        status = res.ok ? 502 : res.status;
        const page = res.ok && parsePage(await res.json(), tenant, after, 100);
        controller.signal.throwIfAborted();
        clearTimeout(timer);
        if (!page) throw Error();
        nextRows.push(...page.events);
        if (page.events.length) nextPageCount++;
        after = page.nextCursor;
        hasMore = page.hasMore;
        if (!hasMore) break;
      }
      setRows(prev => reload ? nextRows : prev.concat(nextRows));
      setLoadedPages(nextPageCount);
      setCursor(after);
      setMore(hasMore);
      setState("ready");
    } catch {
      if (active.current !== controller || (controller.signal.aborted && controller.signal.reason !== "timeout")) return;
      setRows([]);
      setLoadedPages(0);
      setCursor("0");
      setMore(false);
      setError(failures[controller.signal.aborted ? 504 : status] ?? failures[503]);
      setState("failed");
    } finally {
      clearTimeout(timer);
    }
  }

  const groups = new Map<string, IntegrationEvent[]>();
  for (const row of rows) {
    const key = [row.tenantId,row.engine,row.configurationVersion,row.traceId].join("|");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(row);
  }
  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-3">
      <button className={button} disabled={state === "loading"} onClick={() => load()}>
        {state === "loading" ? "Loading…" : state === "failed" ? "Try again" : state === "idle" ? "Read events" : more ? "Load more" : "Refresh"}
      </button>
      {loadedPages > 0 && <button className={button} disabled={state === "loading"} onClick={() => load(true)}>
        Reload reviews
      </button>}
      <span role="status" className="text-sm text-ink-secondary">{state === "ready" && (rows.length ?
        rows.length + " events · Oldest first by turn" + (more ? " · More available" : "") : "No events recorded.")}</span>
    </div>
    {state === "failed" && <p role="alert">{error}</p>}
    {Array.from(groups, ([key, events]) => {
      const first = events[0];
      return <article key={key} className="overflow-hidden rounded-xl border border-border bg-white">
        <header className="flex flex-wrap items-center justify-between gap-2 bg-slate-50 px-4 py-3">
          <h2 className="font-semibold">{first.engine === "mem0_oss" ? "Mem0 OSS" : first.configurationVersion === "card_v2" ? "Ninai · Card V2" : "Ninai · Unified"}</h2>
          <span className="break-all font-mono text-xs">Trace {first.traceId}</span>
        </header>
        <dl className="flex flex-wrap gap-x-2 border-t border-border px-4 py-2 text-sm">
          <dt className="text-ink-secondary">Answer correctness</dt>
          <dd className="font-medium">{verdictLabel[answerVerdict(events)]}</dd>
        </dl>
        {events.map(row => <EventRow key={row.eventId} row={row} />)}
      </article>;
    })}
  </div>;
}

function EventRow({row}: {row: IntegrationEvent}) {
  const values = {
    Event: row.eventId, Message: row.messageId, Conversation: row.conversationId, Agent: row.agentId,
    Memory: row.memoryId, Model: row.modelId, "Billing operation": row.billingOperationId,
    "Input tokens": row.tokens?.input, "Output tokens": row.tokens?.output, "Cached tokens": row.tokens?.cached,
    Code: row.error?.code,
  };
  return <details className="border-t border-border px-4 py-3 text-sm">
    <summary className="cursor-pointer">
      <span className="font-medium">{STAGE_LABEL[row.stage]}</span>
      <span className={row.outcome === "passed" ? "ml-3 text-teal-800" : "ml-3 text-amber-800"}>
        {row.outcome === "passed" ? "Operation succeeded" : row.outcome}
      </span>
      <span className="mt-1 flex flex-wrap gap-x-4 text-xs text-ink-secondary">
        <span>{row.chatSource === "playground" ? "Playground" : "Connected API"}</span>
        <time dateTime={row.at}>{ist(row.at)}</time>
        <span>Latency {row.latencyMs == null ? "Not recorded" : row.latencyMs + " ms"}</span>
      </span>
    </summary>
    <dl className="mt-3 grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-2">
      {Object.entries(values).map(([label,value]) => <div key={label}>
        <dt className="text-xs text-ink-secondary">{label}</dt>
        <dd className="break-all font-mono text-xs">{value ?? "Not recorded"}</dd>
      </div>)}
    </dl>
  </details>;
}
