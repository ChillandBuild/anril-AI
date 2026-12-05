"use client";
import { useState } from "react";
import { Bot, Loader2, MessageSquare } from "lucide-react";
import { cn } from "@/lib/utils";
import { rupeesText, type VoiceCall } from "@/lib/voiceCampaigns";
import {
  AI_PAUSED_TEXT,
  handoverText,
  meterTiles,
  voiceCampaignsAi,
  type AiConversation,
  type AiMeter,
} from "@/lib/voiceCampaignsAi";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** Shown on a running campaign whose AI agent is not answering. The calls wait and retry by themselves. */
export function AiPausedBanner() {
  return (
    <div role="alert" className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-sm font-semibold text-amber-800">
      {AI_PAUSED_TEXT}
    </div>
  );
}

/** The AI numbers of one campaign: calls, minutes, money, outcomes and how the talking went. */
export function AiMeterTiles({ meter }: { meter: AiMeter }) {
  const tiles = meterTiles(meter, rupeesText);
  return (
    <div className="mt-5">
      <h3 className="flex items-center gap-2 font-headline text-base font-bold text-on-surface"><Bot size={16} /> Anril AI</h3>
      <div className="mt-2 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {tiles.map(([label, value]) => (
          <div key={label} className="rounded-xl bg-surface-low px-4 py-3">
            <p className="font-headline text-xl font-bold text-on-surface">{value}</p>
            <p className="font-body text-xs text-gray-500">{label}</p>
          </div>
        ))}
      </div>
      <p className="mt-2 font-body text-xs text-gray-500">
        Line cost is what the phone line charged. AI voice cost is an estimate of what Google bills your own Gemini key.
      </p>
    </div>
  );
}

function Conversation({ data }: { data: AiConversation }) {
  const lines = data.transcript ?? [];
  if (!data.summary && lines.length === 0) {
    return <p className="mt-2 font-body text-xs text-gray-500">Nothing was kept for this call. You choose what Anril keeps on the Call AI page.</p>;
  }
  return (
    <div className="mt-2 space-y-2 rounded-xl bg-surface-low px-3 py-2.5">
      {data.summary && <p className="font-body text-sm text-on-surface"><span className="font-semibold">Summary: </span>{data.summary}</p>}
      {lines.length > 0 && (
        <ul className="space-y-1">
          {lines.map((l, i) => (
            <li key={i} className={cn("font-body text-sm", l.role === "ai" ? "text-primary-700" : "text-on-surface")}>
              <span className="font-semibold">{l.role === "ai" ? "AI" : "Person"}: </span>{l.text}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Under a person on an AI campaign: why the AI called them what it did, its note, the handover, and the conversation. */
export function AiCallDetails({ call, campaignId }: { call: VoiceCall; campaignId: string }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [data, setData] = useState<AiConversation | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (call.call_kind !== "ai") return null;
  const handover = handoverText(call.ai_handover);

  async function toggle() {
    if (open) { setOpen(false); return; }
    setOpen(true);
    if (data || busy) return;
    setBusy(true);
    setError(null);
    try {
      setData(await voiceCampaignsAi.conversation(campaignId, call.id));
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-1">
      {call.ai_reason && <p className="font-body text-xs text-gray-600">Why: {call.ai_reason}</p>}
      {call.ai_note && <p className="font-body text-xs text-gray-600">Note: {call.ai_note}</p>}
      {handover && <p className="font-body text-xs text-gray-600">{handover}</p>}
      <button
        type="button"
        onClick={() => void toggle()}
        aria-expanded={open}
        className="mt-1 inline-flex items-center gap-1.5 font-label text-xs font-semibold text-primary hover:underline"
      >
        {busy ? <Loader2 size={12} className="animate-spin" /> : <MessageSquare size={12} />}
        {open ? "Hide conversation" : "Conversation"}
      </button>
      {open && !busy && error && <p role="alert" className="mt-1 font-body text-xs text-red-600">{error}</p>}
      {open && data && <Conversation data={data} />}
    </div>
  );
}
