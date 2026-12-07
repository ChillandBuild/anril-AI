"use client";
import { useState } from "react";
import { CalendarClock, Download, Loader2, Pencil } from "lucide-react";
import { ConfirmModal } from "@/components/ConfirmModal";
import { downloadCsv, today, type CsvColumn } from "@/components/chats/exportCsv";
import { allPages } from "@/lib/bulkCallsActions";
import {
  errText, indiaClock, indiaTimeText, scheduleBounds, scheduleIso, scheduleProblem, voiceCampaigns,
  type CampaignSummary, type VoiceCall, type VoiceResult,
} from "@/lib/voiceCampaigns";
import { secondaryBtn } from "./BulkCallsSteps";

const FIELD = "rounded-lg border border-gray-200 px-3 py-1.5 font-body text-sm text-on-surface";
const SMALL = "rounded-lg border border-gray-200 px-3 py-1.5 font-label text-xs font-semibold text-on-surface hover:bg-gray-50 disabled:opacity-50";

/** One small "save this change" form: shows the server's sentence when it refuses. */
function useSave(onSaved: () => Promise<unknown> | void) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(run: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await run();
      await onSaved();
      setEditing(false);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  const close = () => { setEditing(false); setError(null); };
  return { editing, open: () => setEditing(true), close, busy, error, setError, save };
}

/** The campaign's name, with a pencil to change it. */
export function CampaignTitle({ c, canManage, onSaved }: { c: CampaignSummary; canManage: boolean; onSaved: () => Promise<unknown> | void }) {
  const form = useSave(onSaved);
  const [name, setName] = useState(c.name);

  if (!form.editing) {
    return (
      <>
        <h2 className="truncate font-headline text-lg font-bold text-on-surface">{c.name}</h2>
        {canManage && (
          <button type="button" onClick={() => { setName(c.name); form.open(); }} aria-label="Rename this campaign" className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-50 hover:text-on-surface">
            <Pencil size={14} />
          </button>
        )}
      </>
    );
  }
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => { e.preventDefault(); if (name.trim()) void form.save(() => voiceCampaigns.update(c.id, { name: name.trim() })); }}
    >
      <input autoFocus aria-label="Campaign name" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Escape") form.close(); }} className={FIELD} />
      <button type="submit" disabled={form.busy || !name.trim()} className={SMALL}>{form.busy ? "Saving…" : "Save"}</button>
      <button type="button" onClick={form.close} disabled={form.busy} className={SMALL}>Cancel</button>
      {form.error && <p role="alert" className="w-full font-body text-sm text-red-600">{form.error}</p>}
    </form>
  );
}

/** "Scheduled for 8 Dec, 10:00 am" with a way to move it. The server checks the business's calling hours. */
export function ScheduledLine({ c, canManage, onSaved }: { c: CampaignSummary; canManage: boolean; onSaved: () => Promise<unknown> | void }) {
  const form = useSave(onSaved);
  const [at, setAt] = useState("");

  function submit() {
    const problem = scheduleProblem(at);
    const iso = scheduleIso(at);
    if (problem || !iso) { form.setError(problem); return; }
    void form.save(() => voiceCampaigns.update(c.id, { scheduled_for: iso }));
  }

  const bounds = scheduleBounds();
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 font-body text-sm text-gray-700">
      <CalendarClock size={14} className="shrink-0" /> Scheduled for {indiaTimeText(c.scheduled_for)}, India time
      {canManage && !form.editing && (
        <button type="button" onClick={() => { setAt(c.scheduled_for ? indiaClock(new Date(c.scheduled_for)) : ""); form.open(); }} className={SMALL}>Change time</button>
      )}
      {form.editing && (
        <>
          <input type="datetime-local" aria-label="New start time, India time" value={at} min={bounds.min} max={bounds.max} onChange={(e) => setAt(e.target.value)} className={FIELD} />
          <button type="button" onClick={submit} disabled={form.busy} className={SMALL}>{form.busy ? "Saving…" : "Save"}</button>
          <button type="button" onClick={form.close} disabled={form.busy} className={SMALL}>Cancel</button>
        </>
      )}
      {form.error && <p role="alert" className="w-full text-red-600">{form.error}</p>}
    </div>
  );
}

/** "Remove" on a person who is still waiting, behind one "are you sure?". Give it every row: it shows the button
 * only while they wait, and stays mounted so a refusal is still on screen after the row has moved on. */
export function RemoveFromQueue({ campaignId, call, onDone }: { campaignId: string; call: VoiceCall; onDone: () => Promise<unknown> | void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const who = call.name || call.phone;

  async function run() {
    setBusy(true);
    setError(null);
    try {
      await voiceCampaigns.removeCall(campaignId, call.id);
    } catch (err) {
      setError(errText(err));   // usually: the call started ringing while the box was open
    }
    setBusy(false);
    setAsking(false);
    await onDone();
  }

  return (
    <>
      {call.status === "queued" && <button type="button" onClick={() => setAsking(true)} aria-label={`Remove ${who} from the queue`} className={SMALL}>Remove</button>}
      {error && <span role="alert" className="font-body text-xs text-red-600">{error}</span>}
      {asking && (
        <ConfirmModal
          open
          onClose={() => { if (!busy) setAsking(false); }}
          onConfirm={() => void run()}
          title={`Remove ${who} from the queue?`}
          description="They will not be called now. If they were called before, Call again can still list them under that earlier result."
          confirmLabel="Remove"
          cancelLabel="Go back"
          tone="danger"
          loading={busy}
        />
      )}
    </>
  );
}

/** Download what the results list is showing (same filter, list and search), every page of it. Owner only, like
 * the other exports in Anril. */
export function DownloadResults({ campaignId, campaignName, filter, batch, search, columns }: {
  campaignId: string;
  campaignName: string;
  filter?: VoiceResult;
  batch?: string;
  search?: string;
  columns: CsvColumn<VoiceCall>[];
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      const rows = await allPages((offset) => voiceCampaigns.get(campaignId, { limit: 200, offset, result: filter, batch, search }));
      const safeName = campaignName.replace(/[\\/:*?"<>|\s]+/g, "-").replace(/^-|-$/g, "") || "campaign";   // Tamil stays
      downloadCsv(`bulk-calls-${safeName}-${today()}.csv`, rows, columns);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button type="button" onClick={() => void run()} disabled={busy} className={secondaryBtn}>
        {busy ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />} Download
      </button>
      {error && <p role="alert" className="w-full font-body text-sm text-red-600">{error}</p>}
    </>
  );
}
