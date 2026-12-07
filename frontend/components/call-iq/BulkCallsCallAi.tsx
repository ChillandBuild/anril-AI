"use client";
import { useEffect, useState } from "react";
import { Bot, Check, ChevronDown, ClipboardCopy, Loader2 } from "lucide-react";
import { Select } from "@/components/ui/Select";
import { cn } from "@/lib/utils";
import { rupeesText, type VoiceConfig } from "@/lib/voiceCampaigns";
import {
  CALL_AI_LIMITS,
  TRANSCRIPT_OPTIONS,
  voiceCampaignsAi,
  type CallAiPage,
  type CallAiProfile,
  type CallAiTextField,
} from "@/lib/voiceCampaignsAi";
import { CountedField, RadioList } from "./BulkCallsAiParts";
import { GeminiWarning } from "./BulkCallsAiFields";
import { useCanManageBulkCalls } from "./bulkCallsHooks";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

const TEXT_FIELDS: { key: CallAiTextField; label: string; help: string; rows: number }[] = [
  { key: "about", label: "About your business", help: "Who you are, where you are, what you are known for.", rows: 4 },
  { key: "products", label: "Products and prices", help: "What you sell and what it costs. The AI only quotes what is written here.", rows: 6 },
  { key: "questions", label: "Common questions and answers", help: "One question and its answer after another.", rows: 6 },
  { key: "tone", label: "How should the AI sound?", help: 'Example: "Warm and polite. Short sentences. Speak Tamil with simple English words."', rows: 3 },
  { key: "never", label: "What the AI must never say or do", help: 'Example: "Never promise a refund. Never give a medical opinion."', rows: 3 },
];

/** The form itself. Loads the page once when it is first shown. */
function CallAiForm() {
  const canManage = useCanManageBulkCalls();
  const [page, setPage] = useState<CallAiPage | null>(null);
  const [profile, setProfile] = useState<CallAiProfile | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"save" | "copy" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let cancelled = false;
    voiceCampaignsAi.callAi()
      .then((p) => { if (!cancelled) { setPage(p); setProfile(p.profile); } })
      .catch((err) => { if (!cancelled) setLoadError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  if (loadError) return <p className="mt-3 font-body text-sm text-red-600">{loadError}</p>;
  if (!page || !profile) {
    return <p className="mt-3 flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading…</p>;
  }

  const edit = (patch: Partial<CallAiProfile>) => {
    setProfile({ ...profile, ...patch });
    setDirty(true);
    setSaved(false);
  };
  const voices = page.voices.includes(profile.voice) ? page.voices : [profile.voice, ...page.voices];

  async function copyFromWhatsapp() {
    setBusy("copy");
    setError(null);
    try {
      const filled = await voiceCampaignsAi.fromWhatsapp();
      // Only the five text boxes are copied; the voice and the transcript choice stay as they are.
      setProfile((cur) => (cur ? { ...filled.profile, voice: cur.voice, transcript: cur.transcript } : filled.profile));
      setDirty(true);
      setSaved(false);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(null);
    }
  }

  async function save() {
    if (!profile) return;
    setBusy("save");
    setError(null);
    try {
      const next = await voiceCampaignsAi.saveCallAi(profile);
      setPage(next);
      setProfile(next.profile);
      setDirty(false);
      setSaved(true);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(null);
    }
  }

  return (
    <fieldset disabled={!canManage} className="mt-4 border-t border-gray-100 pt-4">
      <GeminiWarning show={!page.has_gemini_key} />
      {canManage && page.has_whatsapp_setup && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={() => void copyFromWhatsapp()}
            disabled={busy !== null}
            className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-4 py-2 font-label text-sm font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50"
          >
            {busy === "copy" ? <Loader2 size={14} className="animate-spin" /> : <ClipboardCopy size={14} />}
            Copy from WhatsApp
          </button>
          <span className="font-body text-xs text-gray-500">Fills the boxes from your WhatsApp setup. Nothing is saved until you press Save.</span>
        </div>
      )}
      <div className="mt-4">
        {TEXT_FIELDS.map((f) => (
          <CountedField
            key={f.key}
            id={`call-ai-${f.key}`}
            label={f.label}
            help={f.help}
            value={profile[f.key]}
            onChange={(v) => edit({ [f.key]: v })}
            max={CALL_AI_LIMITS[f.key]}
            rows={f.rows}
          />
        ))}
      </div>
      <div className="mt-5">
        <p className="font-label text-sm font-semibold text-on-surface">Voice</p>
        <div className="mt-1.5 max-w-xs">
          <Select aria-label="Voice" value={profile.voice} onChange={(v) => edit({ voice: v })} options={voices.map((v) => ({ value: v, label: v }))} />
        </div>
      </div>
      <RadioList
        name="call-ai-transcript"
        legend="What should Anril keep of each AI call?"
        value={profile.transcript}
        onChange={(v) => edit({ transcript: v })}
        options={TRANSCRIPT_OPTIONS}
      />
      {error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{error}</p>}
      {!canManage && <p className="mt-5 font-body text-xs text-gray-500">Only people who can manage Bulk Calls can change this.</p>}
      <div className={canManage ? "mt-5 flex items-center gap-3" : "hidden"}>
        <button
          type="button"
          onClick={() => void save()}
          disabled={busy !== null || !dirty}
          className="inline-flex items-center gap-2 rounded-xl bg-primary px-6 py-2.5 font-label text-sm font-semibold text-white shadow-sm hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy === "save" && <Loader2 size={14} className="animate-spin" />}
          {busy === "save" ? "Saving…" : "Save"}
        </button>
        {saved && <span role="status" className="inline-flex items-center gap-1 font-body text-sm text-green-700"><Check size={14} /> Saved</span>}
        {dirty && !saved && <span className="font-body text-xs text-amber-700">You have changes that are not saved.</span>}
      </div>
    </fieldset>
  );
}

/** The Call AI card on Bulk Calls home: what the AI knows about the business, and this month's AI use.
 *  Shown only when Anril AI is switched on for the account. */
export function BulkCallsCallAi({ config }: { config: VoiceConfig }) {
  const [open, setOpen] = useState(false);
  const ai = config.ai;
  if (!ai?.enabled) return null;
  const u = ai.usage;
  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 font-headline text-base font-bold text-on-surface"><Bot size={16} /> Call AI</h3>
          <p className="font-body text-sm text-on-surface-muted">What Anril AI knows about your business. It uses this on every AI call.</p>
          {u && (
            <p className="mt-1 font-body text-xs text-on-surface-muted">
              This month: {u.calls.toLocaleString("en-IN")} AI {u.calls === 1 ? "call" : "calls"} · {u.minutes.toLocaleString("en-IN")}
              {u.minutes_cap > 0 ? ` of ${u.minutes_cap.toLocaleString("en-IN")}` : ""} minutes · line {rupeesText(u.line_rupees)} · AI voice about {rupeesText(u.provider_rupees)}
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          className="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 px-3 py-1.5 font-label text-xs font-semibold text-on-surface hover:bg-gray-50"
        >
          {open ? "Close" : "Open"} <ChevronDown size={13} className={cn("transition-transform", open && "rotate-180")} />
        </button>
      </div>
      {open && <CallAiForm />}
    </div>
  );
}
