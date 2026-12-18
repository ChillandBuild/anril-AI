"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { AlertCircle, ArrowLeft, ChevronDown, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { getSetup, submitSetup } from "@/lib/templateSetupApi";
import type { SetupTemplate, SetupView, SubmitResponse } from "@/lib/templateSetupApi";
import { Checklist } from "./Checklist";
import { TemplateItem } from "./TemplateItem";
import { initDraft, isSelectable, prettify, toSubmitItem, draftProblem } from "./setupDraft";
import type { Draft } from "./setupDraft";

/** Templates of one group, with each variant placed under the card it belongs to. */
function clusters(list: SetupTemplate[]): { heading: string | null; items: SetupTemplate[] }[] {
  const keys = new Set(list.map((t) => t.key));
  const order: string[] = [];
  const map = new Map<string, SetupTemplate[]>();
  for (const t of list) {
    const root = t.variant_of ?? t.key;
    if (!map.has(root)) { map.set(root, []); order.push(root); }
    map.get(root)!.push(t);
  }
  return order.map((root) => {
    const items = map.get(root)!.sort((a, b) => Number(a.variant_of !== null) - Number(b.variant_of !== null));
    return { heading: keys.has(root) || items.length < 2 ? null : prettify(root), items };
  });
}

function SetupPage() {
  const params = useSearchParams();
  const focusKey = params.get("focus");
  const [view, setView] = useState<SetupView | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [openItems, setOpenItems] = useState<Set<string>>(new Set());
  const [groupOpen, setGroupOpen] = useState<Record<string, boolean>>({});
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [focused, setFocused] = useState<string | null>(null);
  const focusDone = useRef<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const v = await getSetup();
      setView(v);
      setDrafts(Object.fromEntries(v.templates.map((t) => [t.key, initDraft(t)])));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't load your templates.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const byKey = useMemo(() => new Map((view?.templates ?? []).map((t) => [t.key, t])), [view]);

  const jump = useCallback((key: string) => {
    const t = byKey.get(key);
    if (!t) return;
    setGroupOpen((g) => ({ ...g, [t.group]: true }));
    setOpenItems((s) => new Set(s).add(key));
    setFocused(key);
    window.setTimeout(() => document.getElementById(`tpl-${key}`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 80);
  }, [byKey]);

  // Open the ?focus= template once per page visit, not again after every send.
  useEffect(() => {
    if (focusKey && view && focusDone.current !== focusKey) {
      focusDone.current = focusKey;
      jump(focusKey);
    }
  }, [focusKey, view, jump]);

  const patch = (key: string, p: Partial<Draft>) => setDrafts((d) => ({ ...d, [key]: { ...d[key], ...p } }));

  const selected = (view?.templates ?? []).filter((t) => isSelectable(t) && drafts[t.key]?.selected);
  const blocked = selected.filter((t) => draftProblem(t, drafts[t.key]));

  async function send() {
    if (!view || selected.length === 0 || sending) return;
    if (blocked.length) {
      toast.error(`Fix the wording of ${blocked[0].title} first.`);
      jump(blocked[0].key);
      return;
    }
    setSending(true);
    try {
      const out: SubmitResponse = await submitSetup(selected.map((t) => toSubmitItem(t, drafts[t.key])));
      const failed: Record<string, string> = {};
      for (const r of out.results) if (!r.ok) failed[r.key] = r.problem || "WhatsApp did not take this one. Try again.";
      setProblems(failed);
      setView(out);
      const sentOk = new Set(out.results.filter((r) => r.ok).map((r) => r.key));
      setDrafts((old) =>
        Object.fromEntries(
          out.templates.map((t) => [
            t.key,
            sentOk.has(t.key) || !old[t.key] ? initDraft(t) : failed[t.key] ? { ...old[t.key], selected: true } : old[t.key],
          ]),
        ),
      );
      const ok = out.results.filter((r) => r.ok).length;
      const bad = Object.keys(failed).length;
      if (ok) toast.success(`${ok} sent to WhatsApp. It usually takes a few minutes to a day.`);
      if (bad) {
        toast.error(`${bad} could not be sent. The reason is shown on each one.`);
        const first = Object.keys(failed)[0];
        setOpenItems((s) => new Set(s).add(first));
        jump(first);
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't send them. Try again.");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-4 px-1 pb-4">
      <div className="flex items-center gap-3">
        <Link href="/dashboard/templates" className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[#e7e2da] bg-white px-3 text-[12.5px] font-semibold text-ink">
          <ArrowLeft size={14} aria-hidden="true" /> Templates
        </Link>
        <div>
          <h1 className="font-display text-lg font-bold text-ink">Set up templates</h1>
          <p className="text-[12.5px] text-ink-muted">WhatsApp must approve each message once before Anril can send it. Pick what you need and send it all together.</p>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center gap-2 rounded-2xl border border-[#e7e2da] bg-white p-10 text-sm text-ink-muted">
          <Loader2 size={16} className="animate-spin" aria-hidden="true" /> Loading your templates…
        </div>
      )}

      {!loading && error && (
        <div role="alert" className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          <AlertCircle size={15} aria-hidden="true" />
          <span className="flex-1">{error}</span>
          <button type="button" onClick={() => void load()} className="font-semibold underline">Try again</button>
        </div>
      )}

      {!loading && !error && view && (
        <>
          {!view.connected && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
              <AlertCircle size={15} aria-hidden="true" />
              <span className="flex-1">Connect WhatsApp first. Templates can only be sent once your number is connected.</span>
              <Link href="/dashboard/settings/connect-channels" className="font-semibold underline">Connect WhatsApp</Link>
            </div>
          )}
          {view.templates.length === 0 ? (
            <div className="rounded-2xl border border-[#e7e2da] bg-white p-10 text-center text-sm text-ink-muted">
              Nothing to set up yet. When you turn on a feature that needs a message, it shows up here.
            </div>
          ) : (
            <>
              <Checklist view={view} onJump={jump} />
              {view.groups.map((g, gi) => {
                const list = view.templates.filter((t) => t.group === g.key);
                if (list.length === 0) return null;
                const need = list.filter((t) => t.needed && isSelectable(t)).length;
                const ready = list.filter((t) => t.status === "APPROVED").length;
                const open = groupOpen[g.key] ?? need > 0;
                return (
                  <section key={g.key} className="rounded-2xl border border-[#e7e2da] bg-white px-5 py-4">
                    <button type="button" onClick={() => setGroupOpen((o) => ({ ...o, [g.key]: !open }))} aria-expanded={open} className="flex w-full items-center gap-2.5 text-left">
                      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary-700 text-[13px] font-bold text-white">{gi + 1}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-base font-bold text-ink">{g.title}</span>
                        <span className="block text-xs text-ink-muted">{g.hint}</span>
                      </span>
                      <span className="text-xs text-ink-muted">{need > 0 ? `${need} needed` : "Optional"} · {ready} of {list.length} ready</span>
                      <ChevronDown size={16} className={`shrink-0 text-ink-muted transition-transform ${open ? "" : "-rotate-90"}`} aria-hidden="true" />
                    </button>
                    {open && (
                      <div className="mt-2.5">
                        {clusters(list).map((c) => (
                          <div key={c.items[0].key}>
                            {c.heading && <div className="pt-3 text-[13px] font-bold text-ink">{c.heading}</div>}
                            {c.items.map((t) => (
                              <TemplateItem
                                key={t.key}
                                t={t}
                                d={drafts[t.key] ?? initDraft(t)}
                                open={openItems.has(t.key)}
                                focused={focused === t.key}
                                sendProblem={problems[t.key]}
                                indented={t.variant_of !== null && c.items.length > 1}
                                onToggleOpen={() => setOpenItems((s) => { const n = new Set(s); if (n.has(t.key)) n.delete(t.key); else n.add(t.key); return n; })}
                                onChange={(p) => patch(t.key, p)}
                                onReset={() => setDrafts((d) => ({ ...d, [t.key]: { ...initDraft(t), selected: d[t.key]?.selected ?? false } }))}
                              />
                            ))}
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                );
              })}
            </>
          )}

          <div className="sticky bottom-0 z-20 -mx-1 flex flex-wrap items-center gap-3 rounded-2xl border border-[#e7e2da] bg-white px-4 py-3 shadow-[0_-4px_14px_-8px_rgba(0,0,0,0.2)]">
            <div className="min-w-0 flex-1 text-[13px] text-ink-muted">
              {selected.length} selected · {view.todo} still needed for what you&apos;ve turned on
            </div>
            <button
              type="button"
              className="btn-primary text-sm disabled:opacity-50"
              disabled={!view.connected || selected.length === 0 || sending}
              onClick={() => void send()}
            >
              {sending && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
              {sending ? "Sending…" : `Send ${selected.length} to Meta`}
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={null}>
      <SetupPage />
    </Suspense>
  );
}
