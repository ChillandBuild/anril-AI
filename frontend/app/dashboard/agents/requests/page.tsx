"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { RequestTrace, TraceFeedback } from "@/components/agents/RequestTrace";
import Link from "next/link";
import { FlaskConical, Lock, Plug } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  companionsApi,
  type CompanionRequestKind,
  type CompanionRequestLog,
  type CompanionRequestRow,
} from "@/lib/api";
import { playgroundSetupsApi, type SetupSession } from "@/lib/playgroundSetupsApi";
import { formatMs } from "@/components/agents/playground";
import { KIND_LABEL, barMax, dailyBars, errorRate } from "@/components/agents/requestsView";
import { CARD, ErrorNote, LoadingRows } from "@/components/agents/ui";
import { MobileRecordCard, MobileRecordHeader } from "@/components/MobileRecord";
import { Select } from "@/components/ui/Select";

const DAY_OPTIONS = [1, 7, 30];

function timeLabel(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/**
 * Approved Codex Requests diagnostics view:
 * - Separate Connected API vs Playground toggle (Playground chats are never mixed into Connected API metrics).
 * - Latest requests table + Pipeline details inspector keeping message text, memory values, and prompt contents private.
 * - Does not fabricate per-stage timings when the backend only emits total request duration.
 */
export default function RequestsPage() {
  const [source, setSource] = useState<"api" | "playground">("api");
  const [kind, setKind] = useState<CompanionRequestKind | "">("");
  const [status, setStatus] = useState<"ok" | "error" | "">("");
  const [days, setDays] = useState(7);
  const [offset, setOffset] = useState(0);
  const [log, setLog] = useState<CompanionRequestLog | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState<Record<number, string>>({});
  const [feedbackPersisted, setFeedbackPersisted] = useState<Record<number, boolean>>({});
  // Hidden until the server confirms feedback can be stored; a failed read keeps it hidden.
  const [feedbackStoragePending, setFeedbackStoragePending] = useState(true);
  const [feedbackSaving, setFeedbackSaving] = useState<Record<number, boolean>>({});
  const [feedbackError, setFeedbackError] = useState<Record<number, string>>({});
  const [pgSessions, setPgSessions] = useState<{ characterName: string; characterId: string; session: SetupSession }[] | null>(null);
  const [pgError, setPgError] = useState("");
  const latest = useRef(0);
  const load = useCallback(() => {
    const request = ++latest.current;
    if (source === "playground") {
      setPgError("");
      companionsApi
        .list()
        .then(async (chars) => {
          const all: { characterName: string; characterId: string; session: SetupSession }[] = [];
          await Promise.all(
            chars.map(async (c) => {
              try {
                const st = await playgroundSetupsApi.state(c.id);
                for (const s of st.sessions) {
                  all.push({ characterName: c.name, characterId: c.id, session: s });
                }
              } catch {
                /* character may be on legacy engine or flag off */
              }
            }),
          );
          all.sort((a, b) => (b.session.created_at || "").localeCompare(a.session.created_at || ""));
          if (latest.current === request) setPgSessions(all);
        })
        .catch((e: Error) => {
          if (latest.current === request) {
            setPgError(e.message || "Could not load Playground sessions.");
            setPgSessions([]);
          }
        });
      return;
    }
    setError("");
    setLog(null);
    companionsApi
      .requests({ kind, status, days, offset, limit: 100 })
      .then((res) => {
        if (latest.current !== request) return;
        setLog(res);
        setSelectedId((prev) => (prev !== null && res.requests.some((r) => r.id === prev) ? prev : res.requests[0]?.id ?? null));
        if (res.requests.length > 0) {
          companionsApi
            .requestFeedback(res.requests.map((r) => r.id))
            .then((fb) => {
              if (latest.current !== request) return;
              setFeedbackStoragePending(Boolean(fb.storage_pending));
              const nextMap: Record<number, string> = {};
              const nextPersisted: Record<number, boolean> = {};
              for (const [rid, entry] of Object.entries(fb.feedback || {})) {
                const num = Number(rid);
                if (Number.isFinite(num)) {
                  nextMap[num] = entry.category;
                  nextPersisted[num] = true;
                }
              }
              setFeedback((prev) => ({ ...prev, ...nextMap }));
              setFeedbackPersisted((prev) => ({ ...prev, ...nextPersisted }));
            })
            .catch(() => { /* keep page working if feedback fetch fails */ });
        }
      })
      .catch((e: Error) => { if (latest.current === request) setError(e.message || "Could not load requests."); });
  }, [source, kind, status, days, offset]);
  useEffect(load, [load]);

  const handleSaveFeedback = async (requestId: number, value: string) => {
    setFeedbackSaving((prev) => ({ ...prev, [requestId]: true }));
    setFeedbackError((prev) => ({ ...prev, [requestId]: "" }));
    try {
      const saved = await companionsApi.saveRequestFeedback(requestId, value);
      setFeedback((prev) => ({ ...prev, [requestId]: value }));
      setFeedbackPersisted((prev) => ({ ...prev, [requestId]: Boolean(saved.persisted) }));
      setFeedbackStoragePending(Boolean(saved.storage_pending));
    } catch (e) {
      setFeedbackError((prev) => ({ ...prev, [requestId]: (e as Error).message || "Could not save feedback." }));
    } finally {
      setFeedbackSaving((prev) => ({ ...prev, [requestId]: false }));
    }
  };

  const bars = log ? dailyBars(log.daily, days) : [];
  const max = barMax(bars);
  const selectedRow: CompanionRequestRow | null =
    log?.requests.find((r) => r.id === selectedId) ?? log?.requests[0] ?? null;

  return (
    <div className="w-full space-y-4 p-4 sm:p-6">
      <section className={cn(CARD, "space-y-3")}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Request source">
            <button
              type="button"
              aria-pressed={source === "api"}
              onClick={() => setSource("api")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors",
                source === "api"
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
              )}
            >
              <Plug size={13} aria-hidden="true" />
              Connected API
            </button>
            <button
              type="button"
              aria-pressed={source === "playground"}
              onClick={() => setSource("playground")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors",
                source === "playground"
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
              )}
            >
              <FlaskConical size={13} aria-hidden="true" />
              Playground
            </button>
          </div>

          {source === "api" && (
            <div className="flex flex-wrap items-center gap-2">
              <Select
                size="sm"
                aria-label="Kind"
                className="w-auto min-w-[140px]"
                value={kind}
                onChange={(v) => { setOffset(0); setKind(v as CompanionRequestKind | ""); }}
                options={[
                  { value: "", label: "All kinds" },
                  ...(Object.keys(KIND_LABEL) as CompanionRequestKind[]).map((k) => ({ value: k, label: KIND_LABEL[k] })),
                ]}
              />
              <Select
                size="sm"
                aria-label="Result"
                className="w-auto min-w-[130px]"
                value={status}
                onChange={(v) => { setOffset(0); setStatus(v as "ok" | "error" | ""); }}
                options={[
                  { value: "", label: "All results" },
                  { value: "ok", label: "Succeeded" },
                  { value: "error", label: "Failed" },
                ]}
              />
              <div role="radiogroup" aria-label="Time range" className="flex gap-1 rounded-xl bg-surface-mid p-1">
                {DAY_OPTIONS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    role="radio"
                    aria-checked={days === d}
                    onClick={() => { setOffset(0); setDays(d); }}
                    className={cn("rounded-lg px-3 py-1 text-xs font-medium", days === d ? "bg-white text-ink shadow-sm" : "text-ink-secondary hover:text-ink")}
                  >
                    {d === 1 ? "24 h" : `${d} days`}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
        <p className="flex items-center gap-1.5 text-xs text-ink-muted">
          <Lock size={12} className="shrink-0" aria-hidden="true" />
          {source === "api"
            ? "Request IDs, outcomes and total timings. Conversation text, memory values and prompt contents stay private."
            : "Playground test runs are kept separate from your connected app and website requests."}
        </p>
      </section>

      {source === "playground" ? (
        <section className={cn(CARD, "space-y-3")} aria-label="Playground test sessions">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-ink">Playground test sessions</h2>
              <p className="text-xs text-ink-secondary">
                Isolated from your live Connected API request log. Test turns never count against live calls.
              </p>
            </div>
            <Link
              href="/dashboard/agents/playground"
              className="inline-flex items-center gap-1.5 rounded-lg border border-primary/30 bg-primary/5 px-3 py-1.5 text-xs font-semibold text-primary hover:bg-primary/10"
            >
              <FlaskConical size={14} aria-hidden="true" />
              Open Playground
            </Link>
          </div>
          {pgError && <ErrorNote message={pgError} onRetry={load} />}
          {!pgSessions ? (
            <LoadingRows rows={3} />
          ) : pgSessions.length === 0 ? (
            <p className="py-4 text-center text-xs text-ink-secondary">
              No active isolated Playground sessions yet. Open Playground to compare models or test extraction rules.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[540px] text-left text-xs">
                <thead className="border-b border-border-subtle text-ink-muted">
                  <tr>
                    <th className="py-2 pr-3 font-medium">Session</th>
                    <th className="py-2 pr-3 font-medium">Character</th>
                    <th className="py-2 pr-3 font-medium">Mode</th>
                    <th className="py-2 pr-3 font-medium">Turns</th>
                    <th className="py-2 font-medium">Created</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {pgSessions.map(({ characterName, session }) => (
                    <tr key={session.id}>
                      <td className="py-2 pr-3 font-mono text-primary">pg_{session.id.slice(0, 8)}</td>
                      <td className="py-2 pr-3 font-medium text-ink">{characterName}</td>
                      <td className="py-2 pr-3 capitalize text-ink-secondary">{session.mode}</td>
                      <td className="py-2 pr-3 tabular-nums text-ink-secondary">
                        {session.sides.map((s) => `${s.side.toUpperCase()}: ${s.turns}`).join(" · ")}
                      </td>
                      <td className="py-2 text-ink-muted">{timeLabel(session.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : error ? (
        <ErrorNote message={error} onRetry={load} />
      ) : !log ? (
        <LoadingRows rows={4} />
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {[
              { label: "Requests", value: log.total.toLocaleString("en-IN") + (log.capped ? "+" : "") },
              { label: "Failed", value: `${log.errors.toLocaleString("en-IN")} (${errorRate(log.errors, log.total)})` },
              { label: "Median time", value: log.median_ms === null ? "—" : formatMs(log.median_ms) },
            ].map((t) => (
              <div key={t.label} className={cn(CARD, "p-4")}>
                <div className="text-xs text-ink-muted">{t.label}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums text-ink">{t.value}</div>
              </div>
            ))}
          </div>

          {days > 1 && (
            <section className={CARD} aria-labelledby="per-day">
              <h2 id="per-day" className="mb-3 text-sm font-semibold text-ink">Per day</h2>
              <div className="flex h-32 items-end gap-1" role="img" aria-label={bars.map((b) => `${b.date}: ${b.ok} ok, ${b.error} failed`).join("; ")}>
                {bars.map((b) => (
                  <div key={b.date} className="flex h-full min-w-0 flex-1 flex-col justify-end" title={`${b.date}: ${b.ok} ok, ${b.error} failed`}>
                    <div className="w-full rounded-t bg-danger/70" style={{ height: `${(b.error / max) * 100}%` }} />
                    <div className={cn("w-full bg-primary", b.error === 0 && "rounded-t")} style={{ height: `${(b.ok / max) * 100}%` }} />
                  </div>
                ))}
              </div>
              <div className="mt-2 flex justify-between text-xs text-ink-muted">
                <span>{bars[0]?.date}</span>
                <span className="flex gap-3">
                  <span className="flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-primary" aria-hidden="true" /> Succeeded</span>
                  <span className="flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-danger/70" aria-hidden="true" /> Failed</span>
                </span>
                <span>{bars[bars.length - 1]?.date}</span>
              </div>
            </section>
          )}

          <div className="grid gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(280px,0.85fr)] lg:items-start">
            <section className={cn(CARD, "overflow-x-auto p-0")} aria-label="Latest requests">
              <div className="flex items-center justify-between border-b border-border-subtle px-4 py-3">
                <h2 className="text-sm font-semibold text-ink">Latest requests</h2>
                <span className="text-xs text-ink-muted">Connected API</span>
              </div>
              {log.requests.length === 0 ? (
                <p className="p-5 text-sm text-ink-secondary">
                  No calls yet in this range. They show up here once your site or server talks to a character.
                </p>
              ) : (
                <>
                  <div className="space-y-3 p-3 md:hidden">
                    {log.requests.map((r) => {
                      const ok = r.status < 400;
                      return (
                        <MobileRecordCard
                          key={r.id}
                          className={cn("p-3", selectedRow?.id === r.id && "border-primary/40 bg-primary/5")}
                        >
                          <button type="button" onClick={() => setSelectedId(r.id)} className="w-full text-left">
                            <MobileRecordHeader
                              title={r.companion_name ?? "—"}
                              subtitle={`${timeLabel(r.created_at)} · #${r.id}`}
                              aside={
                                <span className={cn("inline-flex rounded-full px-2 py-0.5 text-xs font-medium tabular-nums", ok ? "bg-success/10 text-success" : "bg-danger/10 text-danger")}>
                                  {ok ? "OK" : "Failed"} · {r.status}
                                </span>
                              }
                            />
                            <div className="mt-2 text-[13px] text-ink-secondary">
                              {KIND_LABEL[r.kind] ?? r.kind} · {formatMs(r.ms)}
                            </div>
                            {r.external_user_id && (
                              <div className="mt-1 break-all font-mono text-xs text-ink-secondary">User {r.external_user_id}</div>
                            )}
                          </button>
                        </MobileRecordCard>
                      );
                    })}
                  </div>
                  <table className="hidden w-full min-w-[600px] text-sm md:table">
                    <thead className="border-b border-border-subtle text-left text-xs text-ink-muted">
                      <tr>
                        <th className="px-4 py-2.5 font-medium">Request</th>
                        <th className="px-4 py-2.5 font-medium">Time</th>
                        <th className="px-4 py-2.5 font-medium">Kind</th>
                        <th className="px-4 py-2.5 font-medium">Character</th>
                        <th className="px-4 py-2.5 font-medium">Result</th>
                        <th className="px-4 py-2.5 text-right font-medium">Time taken</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border-subtle">
                      {log.requests.map((r) => {
                        const ok = r.status < 400;
                        const active = selectedRow?.id === r.id;
                        return (
                          <tr key={r.id} aria-selected={active} className={cn(active && "bg-primary/5")}>
                            <td className="px-4 py-2">
                              <button
                                type="button"
                                onClick={() => setSelectedId(r.id)}
                                aria-pressed={active}
                                className="font-mono text-xs font-medium text-primary underline underline-offset-2"
                              >
                                req_{r.id}
                              </button>
                            </td>
                            <td className="whitespace-nowrap px-4 py-2 text-xs text-ink-secondary">{timeLabel(r.created_at)}</td>
                            <td className="px-4 py-2 text-xs text-ink">{KIND_LABEL[r.kind] ?? r.kind}</td>
                            <td className="px-4 py-2 text-xs text-ink">{r.companion_name ?? "—"}</td>
                            <td className="px-4 py-2">
                              <span className={cn("inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold tabular-nums", ok ? "bg-success/10 text-success" : "bg-danger/10 text-danger")}>
                                {ok ? "OK" : "Failed"} · {r.status}
                              </span>
                            </td>
                            <td className="px-4 py-2 text-right font-mono text-xs tabular-nums text-ink-secondary">{formatMs(r.ms)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </>
              )}
              {(offset > 0 || log.has_more) && (
                <div className="flex items-center justify-between border-t border-border-subtle px-4 py-2.5 text-xs">
                  <span className="text-ink-muted">
                    Showing {offset + 1}–{offset + log.requests.length} of {log.total.toLocaleString("en-IN")}{log.capped ? "+" : ""}
                  </span>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      disabled={offset === 0}
                      onClick={() => setOffset((o) => Math.max(0, o - 100))}
                      className="rounded-lg border border-border-subtle px-2.5 py-1 font-medium text-ink disabled:opacity-40"
                    >
                      Previous
                    </button>
                    <button
                      type="button"
                      disabled={!log.has_more}
                      onClick={() => setOffset((o) => o + 100)}
                      className="rounded-lg border border-border-subtle px-2.5 py-1 font-medium text-ink disabled:opacity-40"
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </section>

            {/* Pipeline details inspector (no private text or invented per-stage timings) */}
            <aside className={cn(CARD, "space-y-3")} aria-label="Pipeline details">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-ink">Pipeline details</h2>
                {selectedRow && (
                  <span className="rounded-full bg-primary/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-primary">
                    req_{selectedRow.id}
                  </span>
                )}
              </div>

              {!selectedRow ? (
                <p className="text-xs text-ink-muted">Select a request to inspect its metadata and status.</p>
              ) : (
                <div className="space-y-3">
                  <dl className="divide-y divide-border-subtle rounded-xl border border-border-subtle text-xs">
                    <div className="flex justify-between gap-2 px-3 py-2">
                      <dt className="text-ink-muted">Character</dt>
                      <dd className="font-medium text-ink">{selectedRow.companion_name ?? "—"}</dd>
                    </div>
                    <div className="flex justify-between gap-2 px-3 py-2">
                      <dt className="text-ink-muted">Kind</dt>
                      <dd className="font-medium text-ink">{KIND_LABEL[selectedRow.kind] ?? selectedRow.kind}</dd>
                    </div>
                    <div className="flex justify-between gap-2 px-3 py-2">
                      <dt className="text-ink-muted">User id</dt>
                      <dd className="font-mono text-ink">{selectedRow.external_user_id ?? "—"}</dd>
                    </div>
                    <div className="flex justify-between gap-2 px-3 py-2">
                      <dt className="text-ink-muted">HTTP status</dt>
                      <dd className={cn("font-semibold tabular-nums", selectedRow.status < 400 ? "text-success" : "text-danger")}>
                        {selectedRow.status}
                      </dd>
                    </div>
                    <div className="flex justify-between gap-2 px-3 py-2">
                      <dt className="text-ink-muted">Total time</dt>
                      <dd className="font-mono tabular-nums text-ink">{formatMs(selectedRow.ms)}</dd>
                    </div>
                  </dl>

                  <RequestTrace data={selectedRow.diagnostics} />
                  <TraceFeedback
                    key={selectedRow.id}
                    saved={feedback[selectedRow.id]}
                    persisted={feedbackPersisted[selectedRow.id]}
                    storagePending={feedbackStoragePending}
                    saving={feedbackSaving[selectedRow.id]}
                    error={feedbackError[selectedRow.id]}
                    onSave={(value) => void handleSaveFeedback(selectedRow.id, value)}
                  />
                </div>
              )}
            </aside>
          </div>
        </>
      )}
    </div>
  );
}
