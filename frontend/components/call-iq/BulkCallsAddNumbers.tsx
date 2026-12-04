"use client";
import { useEffect, useState } from "react";
import { Copy, Loader2, Play } from "lucide-react";
import {
  defaultScheduleValue,
  indiaTimeText,
  scheduleIso,
  scheduleProblem,
  voiceCampaigns,
  type CampaignSummary,
  type VoiceAudience,
  type VoiceConfig,
  type VoiceRecording,
} from "@/lib/voiceCampaigns";
import { batchDay } from "@/lib/voiceCampaignsCopy";
import { campaignBadge } from "./BulkCallsResults";
import { WhenToStart } from "./BulkCallsKeys";
import { AudiencePicker, backBtn, primaryBtn } from "./BulkCallsSteps";
import { useBulkAudience } from "./useBulkAudience";

const CARD = "rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-6";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

const PRESS_ONE: Record<string, string> = {
  callback: "Put them on the call-back list",
  connect: "Ring a free telecaller",
  ai: "Hand them to the AI agent",
};

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-surface-low px-4 py-3">
      <p className="font-body text-xs text-gray-500">{label}</p>
      <p className="font-label text-sm font-bold text-on-surface">{value}</p>
    </div>
  );
}

/** "+ Add numbers": more people for a campaign that already ran, in the same results list.
 * Example: "New year offer" (done) + 320 pasted numbers -> 12 already in it are skipped, 303 are added and
 * it starts calling again. Its recording and keys stay as they are (copy it to change them). */
export function BulkCallsAddNumbers({ campaign: c, config, onDone, onBack, onCopy }: {
  campaign: CampaignSummary;
  config: VoiceConfig;
  onDone: (campaignId: string, batchId: string) => void;
  onBack: () => void;
  onCopy: (c: CampaignSummary) => void;
}) {
  const who = useBulkAudience(true, (a: VoiceAudience) => voiceCampaigns.addNumbersPreview(c.id, a));
  const [recordings, setRecordings] = useState<VoiceRecording[] | null>(null);
  const [when, setWhen] = useState<"now" | "later">("now");
  const [scheduleAt, setScheduleAt] = useState(defaultScheduleValue);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.recordings().then((r) => { if (!cancelled) setRecordings(r); }).catch(() => { if (!cancelled) setRecordings([]); });
    return () => { cancelled = true; };
  }, []);

  const badge = campaignBadge(c);
  const live = c.status === "running" || c.status === "scheduled";
  const n = who.preview?.total ?? 0;
  const rec = recordings?.find((r) => r.id === c.recording_id);
  const recText = recordings === null ? "…" : rec ? `${rec.name}${rec.audio_seconds ? ` · ${Math.floor(rec.audio_seconds / 60)}:${String(rec.audio_seconds % 60).padStart(2, "0")}` : ""}` : "Uploaded recording";
  const onInterested = c.on_interested ?? "callback";
  const owner = onInterested === "ai" ? "The AI agent" : c.interested_assign === "auto" ? "Given to a free telecaller" : "Shared list";
  const button = live ? `Add ${n} ${n === 1 ? "number" : "numbers"}` : when === "now" ? `Add ${n} and start calling` : `Add ${n} and schedule`;

  async function add() {
    if (busy) return;
    setError(null);
    const timeProblem = !live && when === "later" ? scheduleProblem(scheduleAt) : null;
    if (timeProblem) { setError(timeProblem); return; }
    setBusy(true);
    try {
      const at = !live && when === "later" ? scheduleIso(scheduleAt) : null;
      const res = await voiceCampaigns.addNumbers(c.id, { ...who.audience(), ...(at ? { scheduled_for: at } : {}) });
      onDone(res.id, res.batch_id);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className={CARD}>
        <div className="flex flex-wrap items-center gap-2.5">
          <h2 className="min-w-0 truncate font-headline text-lg font-bold text-on-surface">Add numbers to {c.name}</h2>
          <span className={`shrink-0 rounded-full border px-2.5 py-0.5 font-label text-[11px] font-bold ${badge.cls}`}>{badge.label}</span>
        </div>
        <p className="mt-1 font-body text-sm text-gray-600">They get the same call as everyone else in this campaign.</p>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Fact label="Recording" value={c.mode === "ai" ? "The AI agent starts the call" : recText} />
          <Fact label="When they press 1" value={PRESS_ONE[onInterested] ?? PRESS_ONE.callback} />
          <Fact label="Pressed-1 people go to" value={owner} />
          <Fact label="Already in this campaign" value={`${c.total_count.toLocaleString("en-IN")} ${c.total_count === 1 ? "person" : "people"}`} />
        </div>
        <p className="mt-3 flex flex-wrap items-center gap-2 font-body text-xs text-gray-500">
          These stay the same. Want a different recording?
          <button type="button" onClick={() => onCopy(c)} className="inline-flex items-center gap-1 rounded-lg border border-gray-200 px-2.5 py-1 font-label text-xs font-semibold text-on-surface hover:bg-gray-50">
            <Copy size={12} /> Copy into a new campaign
          </button>
        </p>
      </div>

      <div className={CARD}>
        <h3 className="font-headline text-base font-bold text-on-surface">Who should get this call?</h3>
        <div className="mt-4"><AudiencePicker {...who.pickerProps} adding /></div>
        <p className="mt-2 font-body text-xs text-gray-500">Up to 5,000 numbers each time you add. A campaign can keep growing.</p>
      </div>

      {n > 0 && !who.pickerProps.previewLoading && (
        <div className={CARD}>
          <h3 className="font-headline text-base font-bold text-on-surface">{live ? "When they get called" : "Start calling"}</h3>
          {c.status === "running" && (
            <p className="mt-3 rounded-xl bg-primary-50 px-4 py-3 font-body text-sm text-primary-700">
              This campaign is calling now. The {n} join the queue after the {c.counts.queued} still waiting.
            </p>
          )}
          {c.status === "scheduled" && (
            <p className="mt-3 rounded-xl bg-primary-50 px-4 py-3 font-body text-sm text-primary-700">
              This campaign starts {indiaTimeText(c.scheduled_for)}. The {n} are called then, along with everyone else.
            </p>
          )}
          {c.status === "stopped" && (
            <p role="alert" className="mt-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 font-body text-sm font-semibold text-amber-800">
              This campaign was stopped{c.finished_at ? ` on ${batchDay(c.finished_at)}` : ""}. Adding numbers will start calling again.
              Only the {n} new {n === 1 ? "person is" : "people are"} called.
              {c.counts.cancelled > 0 && ` The ${c.counts.cancelled} people cancelled when it was stopped stay cancelled.`}
            </p>
          )}
          {!live && (
            <div className="mt-4">
              <WhenToStart when={when} onWhen={setWhen} at={scheduleAt} onAt={setScheduleAt} callingHours={config.calling_hours} disabled={busy} />
            </div>
          )}
          {error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{error}</p>}
          <div className="mt-5 flex justify-between">
            <button type="button" onClick={onBack} className={backBtn}>Back</button>
            <button type="button" onClick={() => void add()} disabled={busy} className={primaryBtn}>
              {busy ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />} {button}
            </button>
          </div>
        </div>
      )}
      {!(n > 0 && !who.pickerProps.previewLoading) && (
        <div className="flex justify-start"><button type="button" onClick={onBack} className={backBtn}>Back</button></div>
      )}
    </div>
  );
}
