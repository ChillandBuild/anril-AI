"use client";
import Link from "next/link";
import useSWR from "swr";
import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, KeyRound, RefreshCw, RotateCcw, Rocket } from "lucide-react";
import { developerFetch } from "@/lib/developer";
import { relTime } from "@/lib/operator";
import { type BackendHealth, type Tone, SEVERITY, errorsTile, failingJobs, seconds, testsTile } from "./health";

interface Schedulers { jobs: { paused: boolean; last_status: string | null; errors_24h: number }[] }

const TONE: Record<Tone | "none", string> = {
  good: "text-emerald-700",
  warn: "text-amber-700",
  bad: "text-rose-700",
  none: "text-ink",
};

function when(at: string) {
  return <span title={new Date(at).toLocaleString("en-IN")}>{relTime(at)}</span>;
}

function Tile({ title, problem, tone = "none", value, children }: {
  title: string; problem?: string | null; tone?: Tone | "none"; value?: ReactNode; children?: ReactNode;
}) {
  return (
    <div className="rounded-card border border-border bg-white p-4 shadow-sm">
      <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{title}</p>
      {problem ? (
        <p className="mt-2 flex items-start gap-1.5 text-sm text-amber-700">
          <KeyRound size={14} className="mt-0.5 shrink-0" aria-hidden /> {problem}
        </p>
      ) : (
        <>
          <p className={`mt-1.5 text-xl font-bold ${TONE[tone]}`}>{value}</p>
          <div className="mt-1 text-xs leading-relaxed text-ink-muted">{children}</div>
        </>
      )}
    </div>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="mt-8">
      <h2 className="text-base font-semibold text-ink">{title}</h2>
      {note && <p className="mt-0.5 text-sm text-ink-muted">{note}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

function Problem({ text }: { text: string }) {
  return <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-700">{text}</p>;
}

export default function BackendHealthPage() {
  const { data, error, isLoading, isValidating, mutate } = useSWR<BackendHealth, Error>(
    "developer:health", () => developerFetch<BackendHealth>("/health"), { refreshInterval: 120_000 },
  );
  const jobs = useSWR<Schedulers, Error>("developer:schedulers", () => developerFetch<Schedulers>("/schedulers"));

  const server = data?.server;
  const run = data?.tests.run;
  const kinds = data?.errors.kinds ?? [];
  const shown = errorsTile(kinds);
  const tile = {
    kinds: data?.errors.total_kinds ?? shown.kinds,
    high: data?.errors.high ?? shown.high,
    lines: data?.errors.lines ?? shown.lines,
  };
  const tests = testsTile(run);
  const failing = jobs.data ? failingJobs(jobs.data.jobs) : null;
  const restarts = server?.restarts ?? [];
  const lastRestart = restarts[0];

  return (
    <div className="mx-auto max-w-5xl px-5 py-8 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-ink">Backend health</h1>
        <button type="button" onClick={() => { mutate(); jobs.mutate(); }} className="flex items-center gap-1.5 text-sm text-ink-muted hover:text-ink">
          <RefreshCw size={14} className={isValidating ? "animate-spin" : ""} aria-hidden /> Refresh
        </button>
      </div>
      <p className="mt-1 text-sm text-ink-muted">
        Read from Render and GitHub when you open this page, kept for a minute{data ? <>. Checked {when(data.checked_at)}</> : null}.
      </p>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">Could not load this page: {error.message}</p>
      )}

      {isLoading && (
        <div aria-label="Loading" className="mt-5 grid animate-pulse gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => <div key={i} className="h-28 rounded-card border border-border bg-surface-mid" />)}
        </div>
      )}

      {data && (
        <>
          <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Tile title="Server" problem={server?.problem} tone={restarts.length ? "warn" : "good"}
              value={restarts.length ? `${restarts.length} ${restarts.length === 1 ? "restart" : "restarts"}` : "Running"}>
              {lastRestart && <p className="mb-0.5">In the last 24 h. Last: {lastRestart.reason}</p>}
              {server?.live ? <>Live since {when(server.live.since)}{server.live.commit ? <>, commit <code>{server.live.commit}</code></> : ", after a settings change"}</> : "No live deploy found"}
            </Tile>
            <Tile title="Tests on main" problem={data.tests.problem} tone={tests.tone} value={tests.label}>
              {run && <>Commit <code>{run.sha}</code>{run.at && <>, {when(run.at)}</>}</>}
            </Tile>
            <Tile title="Errors, 24 h" problem={data.errors.problem} tone={tile.high ? "bad" : tile.kinds ? "warn" : "good"}
              value={tile.kinds ? `${tile.kinds} ${tile.kinds === 1 ? "kind" : "kinds"}` : "None"}>
              {tile.kinds > 0 && <><span className={tile.high ? "font-semibold text-rose-700" : ""}>{tile.high} High</span> · {tile.lines.toLocaleString("en-IN")} lines</>}
            </Tile>
            <Tile title="Scheduled jobs failing" problem={jobs.error ? "Could not read the jobs." : null}
              tone={failing ? "bad" : "good"} value={failing ?? "…"}>
              <Link href="/developer/schedulers" className="text-primary hover:underline">Open Schedulers</Link>
            </Tile>
          </div>

          {run && run.failed.length > 0 && (
            <div className="mt-3 rounded-card border border-rose-200 bg-rose-50/50 px-4 py-3 text-sm">
              {run.failed.map((f) => (
                <p key={f.job} className="text-ink">
                  <span className="font-semibold">{f.job}</span>
                  {f.steps.length > 0 && <> failed at {f.steps.join(", ")}</>}
                  {f.tests.length > 0 && <>: <code className="break-all text-xs">{f.tests.join(", ")}</code></>}
                </p>
              ))}
              {run.url && (
                <a href={run.url} target="_blank" rel="noreferrer" className="mt-1 inline-flex items-center gap-1 text-xs text-primary hover:underline">
                  Open the run on GitHub <ExternalLink size={11} aria-hidden />
                </a>
              )}
            </div>
          )}

          <Section title="Errors, last 24 hours" note="Server log lines marked [ERROR], grouped by kind. Ids, numbers and people are hidden.">
            {data.errors.problem ? <Problem text={data.errors.problem} /> : kinds.length === 0 ? (
              <div className="flex flex-col items-center rounded-card border border-border bg-white px-6 py-10 text-center">
                <CheckCircle2 size={22} className="text-emerald-600" aria-hidden />
                <p className="mt-2 text-sm font-semibold text-ink">No errors in the server log in 24 hours</p>
              </div>
            ) : (
              <ul className="divide-y divide-border-subtle rounded-card border border-border bg-white shadow-sm">
                {kinds.map((k) => (
                  <li key={k.id} className="flex flex-wrap items-start gap-x-4 gap-y-2 px-5 py-4">
                    <span className={`w-16 shrink-0 rounded-full px-2 py-0.5 text-center text-[11px] font-semibold ${SEVERITY[k.severity].badge}`}>
                      {SEVERITY[k.severity].label}
                    </span>
                    <div className="min-w-0 flex-1 basis-60">
                      <p className="break-words text-sm font-semibold text-ink">{k.title}</p>
                      <p className="mt-1 text-xs text-ink-muted">First {when(k.first)} · last {when(k.last)}</p>
                    </div>
                    <p className="shrink-0 text-sm font-semibold text-ink">{k.count.toLocaleString("en-IN")} {k.count === 1 ? "time" : "times"}</p>
                  </li>
                ))}
              </ul>
            )}
            {data.errors.capped && (
              <p className="mt-2 text-xs text-amber-700">Over 1,000 error lines: only the newest 1,000 are counted.</p>
            )}
          </Section>

          <Section title="Deploys and restarts, 7 days">
            {server?.problem ? <Problem text={server.problem} /> : (server?.timeline ?? []).length === 0 ? (
              <p className="rounded-card border border-border bg-white px-5 py-6 text-sm text-ink-muted">Nothing in 7 days.</p>
            ) : (
              <ul className="divide-y divide-border-subtle rounded-card border border-border bg-white shadow-sm">
                {(server?.timeline ?? []).map((t, i) => (
                  <li key={`${t.kind}-${t.at}-${i}`} className="flex items-start gap-3 px-5 py-3 text-sm">
                    {t.kind === "deploy"
                      ? <Rocket size={15} className={`mt-0.5 shrink-0 ${t.status === "failed" ? "text-rose-600" : "text-ink-muted"}`} aria-hidden />
                      : <RotateCcw size={15} className="mt-0.5 shrink-0 text-amber-600" aria-hidden />}
                    <div className="min-w-0 flex-1">
                      {t.kind === "deploy" ? (
                        <p className="text-ink">
                          Deploy <span className={t.status === "failed" ? "font-semibold text-rose-700" : "font-semibold"}>{t.status}</span>
                          {t.commit && <> · <code>{t.commit}</code></>} <span className="text-ink-secondary">{t.text}</span>
                        </p>
                      ) : (
                        <p className="text-ink">
                          Restart <span className="text-ink-secondary">({t.text})</span>
                          {t.status === "down" && <span className="font-semibold text-rose-700"> · not back yet</span>}
                        </p>
                      )}
                    </div>
                    <p className="shrink-0 text-xs text-ink-muted">
                      {t.seconds ? `${seconds(t.seconds)} · ` : ""}{when(t.at)}
                    </p>
                  </li>
                ))}
              </ul>
            )}
            {server?.capped && <p className="mt-2 text-xs text-amber-700">A busy week: the oldest entries may be missing.</p>}
          </Section>

          <p className="mt-6 flex items-start gap-1.5 text-xs leading-relaxed text-ink-muted">
            <AlertTriangle size={12} className="mt-0.5 shrink-0" aria-hidden />
            Every 15 minutes the same errors and failed test runs are added to Bugs and fixes. A test bug closes itself
            when main passes again; a server-log bug stays until someone closes it.
          </p>
        </>
      )}
    </div>
  );
}
