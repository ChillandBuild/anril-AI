"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Pin, Sparkles } from "lucide-react";
import useSWR from "swr";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { propertiesApi } from "@/lib/propertiesApi";
import { askExamples, isSavedPin } from "./askExamples";
import { overviewKind } from "./overviewCardOrder";
import { MiniChart } from "@/components/analytics/MiniChart";
import { askQuestion, cleanChart, getAskPins, safeLinks, saveAskPins, type AskResult } from "@/lib/reportsApi";
import { ErrorBox } from "./reportsUi";

export function AskTab() {
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [result, setResult] = useState<AskResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const { role, permissions } = useAuthRole();
  const canPin = role === "owner" || permissions.includes("settings.manage");
  const canReadType = role === "owner" || permissions.includes("catalog.view") || permissions.includes("catalog.manage");
  const { data: business } = useSWR(canReadType ? "properties/availability" : null, propertiesApi.availability, {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  const canSeeMoney = role === "owner" || permissions.includes("deals.view");
  const [pins, setPins] = useState<string[]>([]);
  const [pinsLoaded, setPinsLoaded] = useState(false);
  const [asked, setAsked] = useState("");
  const [pinMsg, setPinMsg] = useState<string | null>(null);
  const params = useSearchParams();
  const startedRef = useRef(false);

  useEffect(() => {
    getAskPins().then(setPins).catch(() => setPins([])).finally(() => setPinsLoaded(true));
  }, []);

  const ask = useCallback(async (text: string) => {
    const q = text.trim();
    if (!q) return;
    setQuestion(q);
    setAsking(true);
    setError(null);
    setResult(null);
    setPinMsg(null);
    try {
      setResult(await askQuestion(q));
      setAsked(q);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't get an answer. Try again.");
    } finally {
      setAsking(false);
    }
  }, []);

  useEffect(() => {
    const q = params.get("q");
    if (!q || !pinsLoaded || startedRef.current) return;
    startedRef.current = true;
    // Only a saved pin runs by itself; any other link text just fills the box and waits for a tap.
    if (isSavedPin(q, pins)) void ask(q);
    else setQuestion(q);
  }, [params, ask, pins, pinsLoaded]);

  async function handleAsk(e: React.FormEvent) {
    e.preventDefault();
    if (asking) return;
    await ask(question);
  }

  const pinned = pins.some((p) => p.toLowerCase() === asked.toLowerCase());
  async function pin() {
    if (pins.length >= 5) { setPinMsg("Unpin one first. You can pin up to 5 questions."); return; }
    try {
      setPins(await saveAskPins([...pins, asked]));
      setPinMsg("Pinned to Overview.");
    } catch (err) {
      setPinMsg(err instanceof Error ? err.message : "Could not pin it. Try again.");
    }
  }

  const chart = cleanChart(result?.chart);
  const links = safeLinks(result?.links);

  return (
    <div className="rounded-2xl border border-surface-mid/80 bg-white/95 p-4 shadow-sm">
      <div className="mb-3 flex items-center gap-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-primary-50 text-primary-700 ring-1 ring-primary-100">
          <Sparkles size={13} />
        </span>
        <h2 className="font-label text-sm font-bold text-on-surface">Ask a question</h2>
      </div>
      <p className="mb-3 font-label text-xs text-[#556274]">Ask in Tamil, Tanglish or English. You get the answer in the same way.</p>
      <form onSubmit={handleAsk} className="flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          aria-label="Your question"
          placeholder="e.g. How many hot chats came from Instagram this week?"
          className="h-11 min-w-0 flex-1 rounded-xl border border-surface-mid bg-surface-low px-3 font-body text-sm outline-none focus:border-primary"
        />
        <button
          type="submit"
          disabled={asking || !question.trim()}
          className="h-11 rounded-xl bg-primary px-5 font-label text-sm font-bold text-white transition-colors hover:bg-primary/90 disabled:opacity-40"
        >
          {asking ? "Asking…" : "Ask"}
        </button>
      </form>
      {!result && !asking && (
        <div data-print-hide className="mt-3 flex flex-wrap gap-2">
          {askExamples(overviewKind(business?.business_type), canSeeMoney).map((q) => (
            <button key={q} type="button" onClick={() => void ask(q)} className="max-w-full rounded-full bg-surface-low px-3 py-1.5 text-left font-label text-xs text-on-surface ring-1 ring-surface-mid hover:bg-primary-50">
              {q}
            </button>
          ))}
        </div>
      )}
      {error && <div className="mt-3"><ErrorBox message={error} /></div>}
      {result && (
        <div className="mt-3 space-y-3 rounded-xl bg-surface-low p-3">
          <p className="whitespace-pre-wrap font-body text-sm text-on-surface">{result.answer}</p>
          {chart && <MiniChart chart={chart} />}
          {canPin && asked && (
            <div data-print-hide className="flex flex-wrap items-center gap-2">
              {!pinned && <button type="button" onClick={pin} className="flex items-center gap-2 rounded-xl border border-[#e2e8f0] bg-white px-3 py-2 font-label text-xs font-bold text-[#0A1528] hover:bg-[#f1f5f9]">
                <Pin size={12} /> Pin to Overview
              </button>}
              {pinMsg && <span className="font-label text-xs text-[#556274]">{pinMsg}</span>}
            </div>
          )}
          {links.length > 0 && (
            <div data-print-hide className="flex flex-wrap gap-2">
              {links.map((l) => (
                <Link key={l.href + l.label} href={l.href} className="rounded-xl bg-white px-3 py-2 font-label text-xs font-bold text-primary ring-1 ring-primary-200 hover:bg-primary-50">
                  {l.label}
                </Link>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
