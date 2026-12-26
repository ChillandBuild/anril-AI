"use client";
import { type PointerEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Lock, Maximize2, Trash2, ZoomIn, ZoomOut } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  companionsApi,
  type ApiError,
  type CompanionDiary,
  type CompanionMemoryFact,
  type CompanionPerson,
} from "@/lib/api";
import { ConfirmModal } from "@/components/ConfirmModal";
import { personLabel } from "@/components/agents/playground";
import { SECTION_LABEL, layoutMemoryGraph } from "@/components/agents/memoryGraph";
import { BTN_SECONDARY, CARD, ErrorNote, LoadingRows, formatDate } from "@/components/agents/ui";

/**
 * One person's memory for one character. Example: Karthik (48213) on
 * Maya: 4 facts as a list or a graph, and the Diary tab (the
 * "earlier today" note plus one line per past day); delete one fact or
 * diary line, or "Delete this person" to wipe their chats and memory with
 * every character.
 */
export function PersonMemory({
  characterId,
  person,
  onForgotten,
}: {
  characterId: string;
  person: CompanionPerson;
  onForgotten: () => void;
}) {
  const [engine, setEngine] = useState<string | null>(null);
  const [loadedScope, setLoadedScope] = useState("");
  const requestId = useRef(0);
  const scope = JSON.stringify([characterId, person.external_user_id]);
  const [facts, setFacts] = useState<CompanionMemoryFact[] | null>(null);
  const [error, setError] = useState("");
  const [privateReason, setPrivateReason] = useState("");
  const [view, setView] = useState<"list" | "diary" | "graph">("list");
  const [confirmForget, setConfirmForget] = useState(false);
  const [busy, setBusy] = useState(false);
  const name = personLabel(person);

  const load = useCallback(() => {
    setError("");
    setPrivateReason("");
    setFacts(null);
    setEngine(null);
    setLoadedScope("");
    const request = ++requestId.current;
    companionsApi
      .personMemory(characterId, person.external_user_id)
      .then((r) => { if (request === requestId.current) { setFacts(r.facts); setEngine(r.engine ?? null); setLoadedScope(scope); } })
      .catch((e: ApiError) => { if (request === requestId.current) { if (e.status === 403) setPrivateReason(e.message); else setError(e.message || "Could not load the memory."); } });
  }, [characterId, person.external_user_id, scope]);
  useEffect(() => { const requests = requestId; setView("list"); setConfirmForget(false); load(); return () => { requests.current++; }; }, [load]);

  const deleteFact = async (fact: CompanionMemoryFact) => {
    try {
      await companionsApi.deleteFact(characterId, person.external_user_id, fact.id);
      setFacts((f) => (f ? f.filter((x) => x.id !== fact.id) : f));
    } catch (e) {
      setError((e as Error).message || "Could not delete the fact.");
    }
  };

  const forget = async () => {
    setBusy(true);
    try {
      await companionsApi.forgetPerson(person.external_user_id);
      setConfirmForget(false);
      onForgotten();
    } catch (e) {
      setError((e as Error).message || "Could not delete this person.");
      setConfirmForget(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={cn(CARD, "space-y-4")} aria-labelledby="person-title">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="person-title" className="text-base font-semibold text-ink">{name}</h2>
          <p className="text-xs text-ink-muted">
            {person.is_test ? "Playground test customer" : `User id ${person.external_user_id}`} · {person.message_count} messages · last seen {formatDate(person.last_seen_at)}
          </p>
        </div>
        <button type="button" onClick={() => setConfirmForget(true)} className={cn(BTN_SECONDARY, "min-h-8 px-3 text-danger")}>
          <Trash2 size={14} aria-hidden="true" /> Delete this person
        </button>
      </div>

      {error && <ErrorNote message={error} onRetry={load} />}

      {privateReason ? (
        <div role="status" className="flex items-start gap-2 rounded-xl bg-surface-mid px-4 py-3 text-sm text-ink-secondary">
          <Lock size={15} className="mt-0.5 shrink-0" aria-hidden="true" /> {privateReason}
        </div>
      ) : facts === null && !error ? (
        <LoadingRows rows={3} />
      ) : facts && loadedScope === scope ? (
        <>
          <div role="tablist" aria-label="View" className="flex flex-wrap gap-1 border-b border-border-subtle">
            {(engine === "mem0_oss" ? (["list", "graph"] as const) : (["list", "diary", "graph"] as const)).map((v) => (
              <button
                key={v}
                type="button"
                role="tab"
                aria-selected={view === v}
                onClick={() => setView(v)}
                className={cn(
                  "-mb-px border-b-2 px-3 py-2 text-xs font-semibold capitalize transition-colors",
                  view === v ? "border-primary text-primary" : "border-transparent text-ink-secondary hover:text-ink",
                )}
              >
                {v === "list" ? "Memories" : v === "graph" ? "Fact graph" : "Diary"}
              </button>
            ))}
          </div>
          {view === "diary" && engine !== "mem0_oss" ? (
            <DiaryView characterId={characterId} externalUserId={person.external_user_id} name={name} />
          ) : facts.length === 0 ? (
            <p className="text-sm text-ink-secondary">No facts remembered about {name} yet.</p>
          ) : view === "list" ? (
            engine === "mem0_oss" ? (
              <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_240px]">
                <FactList key={scope} facts={facts} onDelete={deleteFact} native characterId={characterId} externalUserId={person.external_user_id} onReload={load} />
                <aside className="space-y-3">
                  <ProfileSnapshot native count={facts.length} />
                </aside>
              </div>
            ) : (
              <FactList key={scope} facts={facts} onDelete={deleteFact} native={false} characterId={characterId} externalUserId={person.external_user_id} onReload={load} />
            )
          ) : (
            <div className="space-y-2">
              <GraphLockNote native={engine === "mem0_oss"} />
              <FactGraph name={name} facts={facts} />
            </div>
          )}
        </>
      ) : null}

      <ConfirmModal
        open={confirmForget}
        onClose={() => setConfirmForget(false)}
        onConfirm={forget}
        tone="danger"
        title={`Delete ${name}?`}
        description="This wipes their chats and everything remembered about them, with every one of your characters. It can't be undone. If they message again, they start fresh."
        confirmLabel="Delete this person"
        loading={busy}
        loadingLabel="Deleting…"
      />
    </section>
  );
}

export function FactList({ facts, onDelete, native, characterId, externalUserId, onReload }: { facts: CompanionMemoryFact[]; onDelete: (f: CompanionMemoryFact) => void; native: boolean; characterId: string; externalUserId: string; onReload: () => void }) {
  const [filter, setFilter] = useState<string>("all");
  const filterTags = useMemo(() => {
    const tags = new Set<string>();
    for (const f of facts) {
      tags.add(SECTION_LABEL[f.section]);
      if (Array.isArray(f.categories)) {
        for (const c of f.categories) tags.add(c);
      }
    }
    return Array.from(tags);
  }, [facts]);

  const visible = useMemo(() => {
    if (filter === "all") return facts;
    return facts.filter(
      (f) => SECTION_LABEL[f.section] === filter || (Array.isArray(f.categories) && f.categories.includes(filter)),
    );
  }, [facts, filter]);

  return (
    <div className="space-y-3">
      {filterTags.length > 1 && (
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter memories by topic">
          <button
            type="button"
            aria-pressed={filter === "all"}
            onClick={() => setFilter("all")}
            className={cn(
              "rounded-md border px-2.5 py-1 text-[11px] font-semibold transition-colors",
              filter === "all"
                ? "border-primary/40 bg-primary/10 text-primary"
                : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
            )}
          >
            All ({facts.length})
          </button>
          {filterTags.map((tag) => (
            <button
              key={tag}
              type="button"
              aria-pressed={filter === tag}
              onClick={() => setFilter(tag)}
              className={cn(
                "rounded-md border px-2.5 py-1 text-[11px] font-semibold capitalize transition-colors",
                filter === tag
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border-subtle bg-white text-ink-secondary hover:bg-surface-mid",
              )}
            >
              {tag.replace(/_/g, " ")}
            </button>
          ))}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-border-subtle">
        <div className="flex items-center justify-between border-b border-border-subtle px-4 py-2.5">
          <div>
            <h3 className="text-sm font-semibold text-ink">Memory explorer</h3>
            <p className="text-[11px] text-ink-muted">Facts learned from conversations</p>
          </div>
          <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-[11px] font-semibold tabular-nums text-primary">
            {visible.length} {visible.length === 1 ? "fact" : "facts"}
          </span>
        </div>
        <ul className="divide-y divide-border-subtle">
          {visible.map((f) => (
            <li key={f.id} className="px-4 py-3">
              <div className="flex items-start justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="rounded bg-primary/10 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-primary">
                    {SECTION_LABEL[f.section]}
                  </span>
                  {f.categories?.map((cat) => (
                    <span
                      key={cat}
                      className="rounded bg-surface-mid px-2 py-0.5 text-[10px] font-medium capitalize text-ink-secondary"
                    >
                      {cat.replace(/_/g, " ")}
                    </span>
                  ))}
                  {f.partially_outdated && (
                    <span className="rounded bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900">
                      Partially outdated
                    </span>
                  )}
                  {f.invented_dates && f.invented_dates.length > 0 && (
                    <span className="rounded bg-danger/10 px-2 py-0.5 text-[10px] font-semibold text-danger">
                      Unverified date
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => onDelete(f)}
                  aria-label={`Delete fact: ${f.text}`}
                  className="shrink-0 rounded-lg p-1 text-ink-muted hover:bg-danger/5 hover:text-danger"
                >
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </div>
              {native && <FactActions key={f.id} fact={f} characterId={characterId} externalUserId={externalUserId} onReload={onReload} />}
              <p className={cn("mt-1.5 text-sm text-ink", f.status === "closed" && "text-ink-muted line-through")}>
                {f.text}
              </p>
              <p className="mt-1 text-[11px] text-ink-muted">
                Learned by {f.learned_by}
                {f.valid_from ? ` · since ${formatDate(f.valid_from)}` : ""}
                {f.status === "closed" ? ` · no longer true${f.valid_to ? ` from ${formatDate(f.valid_to)}` : ""}` : ""}
              </p>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}


function FactActions({ fact, characterId, externalUserId, onReload }: { fact: CompanionMemoryFact; characterId: string; externalUserId: string; onReload: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(fact.text);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<{
    at: string | null;
    event: string;
    old_memory?: string | null;
    new_memory?: string | null;
    actor_id?: string | null;
    role?: string | null;
  }[] | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const loadHistory = async () => {
    if (showHistory) { setShowHistory(false); return; }
    setShowHistory(true);
    setError("");
    setBusy(true);
    try { const result = await companionsApi.factHistory(characterId, externalUserId, fact.id); if (mounted.current) setHistory(result.changes); }
    catch (e) { if (mounted.current) setError((e as Error).message || "Could not load history."); }
    finally { if (mounted.current) setBusy(false); }
  };
  const save = async () => {
    setBusy(true); setError("");
    try { await companionsApi.correctFact(characterId, externalUserId, fact.id, fact.text, text.trim()); if (mounted.current) onReload(); }
    catch (e) { if (mounted.current) { setError((e as Error).message || "Could not update this fact."); setConfirm(false); } }
    finally { if (mounted.current) setBusy(false); }
  };
  return <div className="mt-2 space-y-2 text-xs">
    <div className="flex flex-wrap gap-2">
      <button type="button" className={BTN_SECONDARY} aria-label={`Edit fact: ${fact.text}`} onClick={() => { setEditing(true); setText(fact.text); setError(""); }}>Edit</button>
      <button type="button" className={BTN_SECONDARY} aria-expanded={showHistory} aria-label={`History for fact: ${fact.text}`} onClick={() => void loadHistory()}>History</button>
    </div>
    {editing && <div className="space-y-2"><label className="block" htmlFor={`edit-fact-${fact.id}`}>Corrected fact</label><textarea id={`edit-fact-${fact.id}`} className="w-full rounded-lg border border-border-subtle p-2 text-sm" value={text} onChange={(e) => { setText(e.target.value); setConfirm(false); }} />
      {!confirm ? <div className="flex gap-2"><button type="button" className={BTN_SECONDARY} disabled={!text.trim() || text.trim() === fact.text || busy} onClick={() => setConfirm(true)}>Review correction</button><button type="button" className={BTN_SECONDARY} onClick={() => setEditing(false)}>Cancel</button></div> : <div role="alertdialog" aria-label="Confirm fact correction" className="space-y-2 rounded-lg bg-surface-mid p-3"><p>Saving may re-embed this fact and incur a provider charge. Confirm to update it.</p><div className="flex gap-2"><button type="button" className={BTN_SECONDARY} disabled={busy} onClick={() => void save()}>{busy ? "Saving…" : "Confirm correction"}</button><button type="button" className={BTN_SECONDARY} disabled={busy} onClick={() => setConfirm(false)}>Cancel</button></div></div>}
    </div>}
    {error && <p role="alert" className="text-danger">{error}</p>}
    {showHistory && (
      <div aria-live="polite" className="rounded-lg border border-border-subtle bg-surface-mid/30 p-2.5">
        {busy && !history ? (
          "Loading history…"
        ) : history ? (
          history.length ? (
            <ul className="space-y-2">
              {history.map((change, i) => {
                const sourceLabel = change.actor_id || change.role || "Not recorded";
                const eventLabel =
                  change.event === "ADD"
                    ? "Added"
                    : change.event === "UPDATE"
                      ? "Updated"
                      : change.event === "DELETE"
                        ? "Deleted"
                        : change.event;
                return (
                  <li key={i} className="space-y-1 border-b border-border-subtle pb-2 last:border-b-0 last:pb-0">
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className={cn(
                        "rounded-full px-2 py-0.5 text-[10px] font-semibold",
                        change.event === "DELETE"
                          ? "bg-danger/10 text-danger"
                          : change.event === "UPDATE"
                            ? "bg-primary/10 text-primary"
                            : "bg-success/10 text-success",
                      )}>
                        {eventLabel}
                      </span>
                      <span className="text-[11px] text-ink-muted">
                        {change.at ? formatDate(change.at) : "Time not available"} · Source: {sourceLabel}
                      </span>
                    </div>
                    {change.old_memory != null || change.new_memory != null ? (
                      <div className="space-y-0.5 text-[11px]">
                        {change.old_memory != null && (
                          <p className="text-ink-muted">
                            <span className="font-medium">Previous:</span>{" "}
                            <span className="line-through">{change.old_memory || "—"}</span>
                          </p>
                        )}
                        {change.new_memory != null && (
                          <p className="text-ink">
                            <span className="font-medium">Current:</span> {change.new_memory || "—"}
                          </p>
                        )}
                      </div>
                    ) : (
                      <p className="text-[11px] text-ink-muted">Previous/current text not recorded for this entry.</p>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            "No history available."
          )
        ) : null}
      </div>
    )}
  </div>;
}

/** "2026-11-09" → "9 Nov 2026", read as a calendar day (never shifted by the viewer's timezone). */
function dayLabel(day: string | null): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(day ?? "");
  if (!m) return "—";
  return formatDate(new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
}

// The diary job clears the note within an hour of the person's midnight; until then it is yesterday's.
function recapLabel(day: string | null): string {
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  return !day || day === today ? "Earlier today" : `So far on ${dayLabel(day)}`;
}

type DiaryTarget = { kind: "today" } | { kind: "day"; day: string };

/** 409: this character's memory system keeps no diary. That's a fact to state, not a failure to retry. */
export function diaryLoadFailure(e: ApiError): { kind: "not_kept" | "error"; message: string } {
  if (e.status === 409) {
    return { kind: "not_kept", message: e.message || "The diary isn't available for this character's memory system." };
  }
  return { kind: "error", message: e.message || "Could not load the diary." };
}

/** The character's own diary about this person: what it re-reads before each reply. */
function DiaryView({ characterId, externalUserId, name }: { characterId: string; externalUserId: string; name: string }) {
  const [diary, setDiary] = useState<CompanionDiary | null>(null);
  const [error, setError] = useState("");
  const [notKept, setNotKept] = useState("");
  const [target, setTarget] = useState<DiaryTarget | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setError("");
    setNotKept("");
    setDiary(null);
    companionsApi
      .personDiary(characterId, externalUserId)
      .then(setDiary)
      .catch((e: ApiError) => {
        const out = diaryLoadFailure(e);
        if (out.kind === "not_kept") setNotKept(out.message);
        else setError(out.message);
      });
  }, [characterId, externalUserId]);
  useEffect(load, [load]);

  const remove = async () => {
    if (!target) return;
    setBusy(true);
    try {
      if (target.kind === "today") {
        await companionsApi.deleteRecap(characterId, externalUserId);
        setDiary((d) => (d ? { ...d, today: null } : d));
      } else {
        await companionsApi.deleteDiaryDay(characterId, externalUserId, target.day);
        setDiary((d) => (d ? { ...d, days: d.days.filter((x) => x.day !== target.day) } : d));
      }
      setTarget(null);
    } catch (e) {
      setError((e as Error).message || "Could not delete it.");
      setTarget(null);
    } finally {
      setBusy(false);
    }
  };

  if (notKept) return <p className="text-sm text-ink-secondary">{notKept}</p>;
  if (error) return <ErrorNote message={error} onRetry={load} />;
  if (!diary) return <LoadingRows rows={3} />;
  if (!diary.today && diary.days.length === 0) {
    return (
      <p className="text-sm text-ink-secondary">
        No diary about {name} yet. A line is written after each day with at least 3 messages from them.
      </p>
    );
  }
  return (
    <>
      <ul className="divide-y divide-border-subtle">
        {diary.today && (
          <DiaryRow
            label={recapLabel(diary.today.day)}
            text={diary.today.text}
            multiline
            onDelete={() => setTarget({ kind: "today" })}
            deleteLabel="Delete the note from earlier today"
          />
        )}
        {diary.days.map((d) => (
          <DiaryRow
            key={d.day}
            label={dayLabel(d.day)}
            text={d.text}
            onDelete={() => setTarget({ kind: "day", day: d.day })}
            deleteLabel={`Delete the diary line for ${dayLabel(d.day)}`}
          />
        ))}
      </ul>
      <ConfirmModal
        open={target !== null}
        onClose={() => setTarget(null)}
        onConfirm={remove}
        tone="danger"
        title={target?.kind === "today" ? "Delete the note from earlier today?" : `Delete the line for ${target?.kind === "day" ? dayLabel(target.day) : ""}?`}
        description={`The character won't see it again before replying to ${name}. The chat messages themselves stay. It can't be undone.`}
        confirmLabel="Delete"
        loading={busy}
        loadingLabel="Deleting…"
      />
    </>
  );
}

function DiaryRow({
  label,
  text,
  multiline = false,
  onDelete,
  deleteLabel,
}: {
  label: string;
  text: string;
  multiline?: boolean;
  onDelete: () => void;
  deleteLabel: string;
}) {
  return (
    <li className="flex items-start gap-3 py-2.5">
      <span className="mt-0.5 w-24 shrink-0 text-xs font-medium text-ink-muted">{label}</span>
      <p className={cn("min-w-0 flex-1 text-sm text-ink", multiline && "whitespace-pre-line")}>{text}</p>
      <button type="button" onClick={onDelete} aria-label={deleteLabel} className="rounded-lg p-1.5 text-ink-muted hover:bg-danger/5 hover:text-danger">
        <Trash2 size={14} aria-hidden="true" />
      </button>
    </li>
  );
}

type ViewBox = { x: number; y: number; w: number; h: number };
const MAX_ZOOM = 4;
const MIN_ZOOM = 0.5;
const ZOOM_STEP = 1.25;

function FactGraph({ name, facts }: { name: string; facts: CompanionMemoryFact[] }) {
  const { nodes, edges, width, height } = useMemo(() => layoutMemoryGraph(name, facts), [name, facts]);
  const byId = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  const home = useMemo<ViewBox>(() => ({ x: 0, y: 0, w: width, h: height }), [width, height]);
  const [box, setBox] = useState<ViewBox>(home);
  useEffect(() => setBox(home), [home]);
  const svgRef = useRef<SVGSVGElement>(null);
  const drag = useRef<{ px: number; py: number; box: ViewBox } | null>(null);
  const zoom = width / box.w;

  // Zoom around a point given as a fraction of the visible area (default: its centre).
  const zoomBy = useCallback(
    (factor: number, fx = 0.5, fy = 0.5) =>
      setBox((b) => {
        const w = Math.min(width / MIN_ZOOM, Math.max(width / MAX_ZOOM, b.w / factor));
        const h = (w * height) / width;
        return { x: b.x + fx * (b.w - w), y: b.y + fy * (b.h - h), w, h };
      }),
    [width, height],
  );

  // Trackpad pinch (and Ctrl/⌘ + scroll) zooms at the cursor; a plain scroll still scrolls the page.
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const r = svg.getBoundingClientRect();
      zoomBy(Math.exp(-e.deltaY * 0.01), (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, [zoomBy]);

  const onPointerDown = (e: PointerEvent<SVGSVGElement>) => {
    if (e.button !== 0) return;
    drag.current = { px: e.clientX, py: e.clientY, box };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    if (!d) return;
    const r = e.currentTarget.getBoundingClientRect();
    setBox({ ...d.box, x: d.box.x - ((e.clientX - d.px) * d.box.w) / r.width, y: d.box.y - ((e.clientY - d.py) * d.box.h) / r.height });
  };
  const endDrag = () => {
    drag.current = null;
  };

  const zoomButton = "rounded-lg p-1.5 text-ink-muted hover:bg-slate-100 hover:text-ink disabled:opacity-40 disabled:hover:bg-transparent";
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-end gap-1">
        <button type="button" onClick={() => zoomBy(1 / ZOOM_STEP)} disabled={zoom <= MIN_ZOOM + 1e-6} aria-label="Zoom out" className={zoomButton}>
          <ZoomOut className="h-4 w-4" />
        </button>
        <span className="w-11 text-center text-xs tabular-nums text-ink-muted" aria-live="polite">
          {Math.round(zoom * 100)}%
        </span>
        <button type="button" onClick={() => zoomBy(ZOOM_STEP)} disabled={zoom >= MAX_ZOOM - 1e-6} aria-label="Zoom in" className={zoomButton}>
          <ZoomIn className="h-4 w-4" />
        </button>
        <button type="button" onClick={() => setBox(home)} aria-label="Fit whole graph" className={zoomButton}>
          <Maximize2 className="h-4 w-4" />
        </button>
      </div>
      <svg
        ref={svgRef}
        viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`}
        role="img"
        aria-label={`Memory graph for ${name}: ${facts.length} facts. Drag to move, pinch or Ctrl + scroll to zoom.`}
        className="mx-auto block w-full max-w-3xl cursor-grab select-none active:cursor-grabbing"
        // Zoomed in: a finger drag pans the graph. At normal size: vertical swipes still scroll the page.
        style={{ touchAction: zoom > 1 ? "none" : "pan-y" }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
      >
        {edges.map((e) => {
          const a = byId.get(e.from)!;
          const b = byId.get(e.to)!;
          // Fact links leave from the section circle's outer edge so they curve clear of the section's label.
          const sx = a.kind === "section" ? a.x + Math.sign(b.x - a.x) * 14 : a.x;
          const mx = (sx + b.x) / 2;
          return <path key={`${e.from}-${e.to}`} d={`M${sx},${a.y} C${mx},${a.y} ${mx},${b.y} ${b.x},${b.y}`} fill="none" stroke="#cbd5e1" strokeWidth={1} />;
        })}
        {nodes.map((n) => (
          <g key={n.id}>
            <title>{n.label}</title>
            <circle
              cx={n.x}
              cy={n.y}
              r={n.kind === "person" ? 22 : n.kind === "section" ? 14 : 5}
              fill={n.kind === "person" ? "#038285" : n.kind === "section" ? "#e6f4f4" : n.closed ? "#cbd5e1" : "#2fb3b6"}
              stroke={n.kind === "section" ? "#038285" : "none"}
            />
            <text x={n.lx} y={n.ly} textAnchor={n.anchor} className={n.kind === "fact" ? "fill-slate-500 text-[9px]" : "fill-slate-800 text-[11px] font-semibold"}>
              {n.text}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}


/** The new memory's roadmap card next to the memories list. Card memory (every live character today): none. */
export function ProfileSnapshot({ native, count }: { native: boolean; count: number }) {
  if (!native) return null;
  return (
    <div className="rounded-xl border border-primary/15 bg-primary/[0.03] p-4">
      <span className="inline-flex items-center gap-1 rounded bg-primary/10 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-primary">
        <Lock size={10} aria-hidden="true" /> Profile snapshot
      </span>
      <h3 className="mt-2.5 text-sm font-semibold text-ink">Derived profile locked</h3>
      <p className="mt-1 text-xs leading-relaxed text-ink-secondary">
        Automatic customer profiles unlock only after live memory accuracy reaches 100% and Phase 5 is approved.
      </p>
      <div className="mt-3 border-t border-primary/10 pt-2.5 text-xs text-ink-muted">
        {count} stored {count === 1 ? "memory" : "memories"}
      </div>
    </div>
  );
}

/** The note above the fact graph about the relationship map to come (new memory only). */
export function GraphLockNote({ native }: { native: boolean }) {
  if (!native) return null;
  return (
    <p className="flex items-center gap-1.5 rounded-lg bg-surface-mid/60 px-3 py-2 text-xs text-ink-secondary">
      <Lock size={12} className="shrink-0 text-ink-muted" aria-hidden="true" />
      Showing stored memories grouped by section. The entity relationship map unlocks in Phase 5 after 100% live accuracy verification.
    </p>
  );
}
