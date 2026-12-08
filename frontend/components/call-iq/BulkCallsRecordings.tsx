"use client";
import { formatDate } from "@/lib/utils";
import { useEffect, useRef, useState } from "react";
import { Loader2, Pause, PhoneIncoming, Play, Upload } from "lucide-react";
import { voiceCampaigns, type VoiceRecording } from "@/lib/voiceCampaigns";
import { useCanManageBulkCalls } from "./bulkCallsHooks";

const MAX_AUDIO_BYTES = 5 * 1024 * 1024;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

function mmss(seconds: number | null): string | null {
  if (seconds == null || !Number.isFinite(seconds)) return null;
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function usedText(n: number): string {
  return n > 0 ? `used in ${n} ${n === 1 ? "campaign" : "campaigns"}` : "not used yet";
}

const SMALL_BTN = "rounded-lg border border-gray-200 px-3 py-1.5 font-label text-xs font-semibold text-on-surface hover:bg-gray-50 disabled:opacity-50";

/** "Your recordings": the saved voice messages. Play, rename, delete, upload, or pick one for a campaign. */
export function BulkCallsRecordings({ onUse, onCount }: {
  onUse: (recording: VoiceRecording) => void;
  /** Tells the page how many recordings there are once they load (and when that changes). */
  onCount?: (count: number) => void;
}) {
  const canManage = useCanManageBulkCalls();
  const [rows, setRows] = useState<VoiceRecording[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadMsg, setUploadMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; text: string } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.recordings()
      .then((r) => { if (!cancelled) setRows((cur) => [...(cur ?? []).filter((c) => !r.some((x) => x.id === c.id)), ...r]); })
      .catch((err) => { if (!cancelled) setLoadError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => { if (rows) onCount?.(rows.length); }, [rows, onCount]);

  useEffect(() => () => { audioRef.current?.pause(); }, []);

  function stopAudio() {
    audioRef.current?.pause();
    audioRef.current = null;
    setPlayingId(null);
  }

  function togglePlay(r: VoiceRecording) {
    if (playingId === r.id) {
      stopAudio();
      return;
    }
    stopAudio();
    setRowError(null);
    const el = new Audio(r.audio_url);
    audioRef.current = el;
    el.onended = () => { if (audioRef.current === el) stopAudio(); };
    el.onerror = () => {
      if (audioRef.current !== el) return;
      stopAudio();
      setRowError({ id: r.id, text: "We could not play this recording. Try again in a moment." });
    };
    setPlayingId(r.id);
    el.play().catch(() => {
      if (audioRef.current !== el) return;
      stopAudio();
      setRowError({ id: r.id, text: "We could not play this recording. Try again in a moment." });
    });
  }

  async function pickFile(f: File) {
    setUploadMsg(null);
    if (f.size > MAX_AUDIO_BYTES) {
      setUploadMsg({ ok: false, text: "This recording is bigger than 5 MB. Please choose a smaller .wav or .mp3 file." });
      return;
    }
    setUploading(true);
    try {
      const rec = await voiceCampaigns.uploadRecording(f);
      setRows((cur) => [rec, ...(cur ?? [])]);
      setLoadError(null);
      setUploadMsg({ ok: true, text: `Saved "${rec.name}". You can use it in any campaign.` });
    } catch (err) {
      setUploadMsg({ ok: false, text: errText(err) });
    } finally {
      setUploading(false);
    }
  }

  async function saveRename(r: VoiceRecording) {
    const name = renameDraft.trim();
    if (!name) {
      setRowError({ id: r.id, text: "Type a name for this recording." });
      return;
    }
    setBusyId(r.id);
    setRowError(null);
    try {
      const updated = await voiceCampaigns.renameRecording(r.id, name);
      setRows((cur) => (cur ?? []).map((x) => (x.id === r.id ? { ...x, ...updated } : x)));
      setRenamingId(null);
    } catch (err) {
      setRowError({ id: r.id, text: errText(err) });
    } finally {
      setBusyId(null);
    }
  }

  async function remove(r: VoiceRecording) {
    setBusyId(r.id);
    setRowError(null);
    if (playingId === r.id) stopAudio();
    try {
      await voiceCampaigns.deleteRecording(r.id);
      setRows((cur) => (cur ?? []).filter((x) => x.id !== r.id));
      setConfirmId(null);
    } catch (err) {
      setRowError({ id: r.id, text: errText(err) });
    } finally {
      setBusyId(null);
    }
  }

  async function setGreeting(r: VoiceRecording, on: boolean) {
    setBusyId(r.id);
    setRowError(null);
    try {
      if (on) await voiceCampaigns.useAsCallbackGreeting(r.id);
      else await voiceCampaigns.stopCallbackGreeting();
      setRows((cur) => (cur ?? []).map((x) => ({ ...x, callback_greeting: on && x.id === r.id })));
    } catch (err) {
      setRowError({ id: r.id, text: errText(err) });
    } finally {
      setBusyId(null);
    }
  }

  function row(r: VoiceRecording) {
    const playing = playingId === r.id;
    const busy = busyId === r.id;
    const len = mmss(r.audio_seconds);
    const date = formatDate(new Date(r.created_at), { short: true });
    return (
      <li key={r.id} className="py-3">
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            onClick={() => togglePlay(r)}
            aria-label={`${playing ? "Pause" : "Play"} ${r.name}`}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary-200 bg-primary-50 text-primary-700 hover:bg-primary-100"
          >
            {playing ? <Pause size={13} /> : <Play size={13} className="translate-x-px" />}
          </button>
          <div className="min-w-0 flex-1 basis-40">
            {renamingId === r.id ? (
              <div className="flex flex-wrap items-center gap-2">
                <input
                  value={renameDraft}
                  onChange={(e) => setRenameDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void saveRename(r);
                    if (e.key === "Escape") { setRenamingId(null); setRowError(null); }
                  }}
                  maxLength={120}
                  autoFocus
                  aria-label="Recording name"
                  className="min-w-0 flex-1 rounded-lg border border-gray-200 px-3 py-1.5 font-body text-sm text-on-surface"
                />
                <button type="button" onClick={() => void saveRename(r)} disabled={busy} className={SMALL_BTN}>
                  {busy ? "Saving…" : "Save"}
                </button>
                <button type="button" onClick={() => { setRenamingId(null); setRowError(null); }} className={SMALL_BTN}>Cancel</button>
              </div>
            ) : (
              <>
                <p className="flex min-w-0 items-center gap-2">
                  <span className="truncate font-body text-sm font-semibold text-on-surface">{r.name}</span>
                  {r.callback_greeting && (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-primary-50 px-2 py-0.5 font-label text-[11px] font-semibold text-primary-700">
                      <PhoneIncoming size={11} /> Call-back greeting
                    </span>
                  )}
                </p>
                <p className="font-body text-xs text-on-surface-muted">
                  {[len, `uploaded ${date}`, usedText(r.used_count)].filter(Boolean).join(" · ")}
                </p>
              </>
            )}
          </div>
          {canManage && renamingId !== r.id && confirmId !== r.id && (
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" onClick={() => onUse(r)} className={SMALL_BTN}>Use in a campaign</button>
              <button type="button" onClick={() => void setGreeting(r, !r.callback_greeting)} disabled={busy} className={SMALL_BTN}
                aria-label={r.callback_greeting ? `Stop using ${r.name} as the call-back greeting` : `Use ${r.name} as the call-back greeting`}>
                {busy ? "Saving…" : r.callback_greeting ? "Stop using as greeting" : "Use as call-back greeting"}
              </button>
              <button type="button" onClick={() => { setRenamingId(r.id); setRenameDraft(r.name); setConfirmId(null); setRowError(null); }} className={SMALL_BTN} aria-label={`Rename ${r.name}`}>Rename</button>
              <button type="button" onClick={() => { setConfirmId(r.id); setRowError(null); }} className={SMALL_BTN} aria-label={`Delete ${r.name}`}>Delete</button>
            </div>
          )}
        </div>
        {confirmId === r.id && (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded-xl border border-red-100 bg-red-50 px-3 py-2">
            <p className="flex-1 basis-48 font-body text-sm text-red-700">
              Delete &quot;{r.name}&quot;? Campaigns that already used it are not affected.
            </p>
            <button type="button" onClick={() => void remove(r)} disabled={busy} className="rounded-lg bg-red-600 px-3 py-1.5 font-label text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50">
              {busy ? "Deleting…" : "Yes, delete"}
            </button>
            <button type="button" onClick={() => setConfirmId(null)} className={SMALL_BTN}>Keep it</button>
          </div>
        )}
        {rowError?.id === r.id && <p role="alert" className="mt-2 font-body text-sm text-red-600">{rowError.text}</p>}
      </li>
    );
  }

  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm md:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="font-headline text-base font-bold text-on-surface">Your recordings</h3>
        {canManage && <button
          type="button"
          onClick={() => fileRef.current?.click()}
          className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-4 py-2 font-label text-sm font-semibold text-on-surface hover:bg-gray-50"
        >
          {uploading ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />}
          {uploading ? "Uploading…" : "Upload recording"}
        </button>}
        <input
          ref={fileRef}
          type="file"
          accept=".wav,.mp3,audio/wav,audio/mpeg"
          className="hidden"
          aria-label="Choose a recording file"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f && !uploading) void pickFile(f);
          }}
        />
      </div>
      <p className="mt-1 font-body text-xs text-on-surface-muted">.wav or .mp3, up to 5 MB and 2 minutes. Upload once, use in any campaign.</p>
      <p className="mt-1 font-body text-xs text-on-surface-muted">
        Your call-back greeting plays first when someone calls your Bulk Calls number back, before the campaign they missed.
      </p>
      <p aria-live="polite" className={uploadMsg ? `mt-2 font-body text-sm ${uploadMsg.ok ? "text-green-700" : "text-red-600"}` : "sr-only"}>
        {uploadMsg?.text ?? ""}
      </p>

      {loadError ? (
        <p className="mt-3 font-body text-sm text-red-600">{loadError}</p>
      ) : !rows ? (
        <p className="mt-3 flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading…</p>
      ) : rows.length === 0 ? (
        <p className="py-6 text-center font-body text-sm text-on-surface-muted">
          No recordings yet.<br />Upload your first voice message to get started.
        </p>
      ) : (
        <ul className="mt-3 divide-y divide-gray-100 border-t border-gray-100">{rows.map(row)}</ul>
      )}
    </div>
  );
}
