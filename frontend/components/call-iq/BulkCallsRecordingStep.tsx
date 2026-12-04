"use client";
import { useEffect, useRef, useState } from "react";
import { Loader2, Pause, Play, Upload } from "lucide-react";
import { cn } from "@/lib/utils";
import { clockText, voiceCampaigns, type VoiceRecording } from "@/lib/voiceCampaigns";
import { CopiedTag } from "./BulkCallsKeys";
import { StepCard, backBtn, primaryBtn } from "./BulkCallsSteps";
import type { StartStepAi } from "./BulkCallsAiFields";

const MAX_AUDIO_BYTES = 5 * 1024 * 1024;
const PLAY_ERROR = "We could not play this recording. Try again in a moment.";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong. Please try again.";
}

/** One recording plays at a time. Returns what the rows need to show and control playback. */
function useOnePlayer() {
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [playError, setPlayError] = useState<{ id: string; text: string } | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEffect(() => () => { audioRef.current?.pause(); }, []);

  function stop() {
    audioRef.current?.pause();
    audioRef.current = null;
    setPlayingId(null);
  }

  function toggle(r: VoiceRecording) {
    if (playingId === r.id) {
      stop();
      return;
    }
    stop();
    setPlayError(null);
    const el = new Audio(r.audio_url);
    audioRef.current = el;
    const fail = () => {
      if (audioRef.current !== el) return;
      stop();
      setPlayError({ id: r.id, text: PLAY_ERROR });
    };
    el.onended = () => { if (audioRef.current === el) stop(); };
    el.onerror = fail;
    setPlayingId(r.id);
    el.play().catch(fail);
  }

  return { playingId, playError, toggle };
}

/** Step 2: pick a saved recording (or upload a new one), then name the campaign. */
export function StepRecording(p: {
  selectedId: string;
  onSelect: (id: string) => void;
  /** Picked on the Home page with "Use in a campaign"; selected here when nothing else is. */
  preselectedRecording: VoiceRecording | null;
  name: string;
  onName: (v: string) => void;
  callerId: string | null;
  /** Set when the AI agent is switched on: adds the "How does the call start?" choice and may hide the recording list. */
  start?: StartStepAi;
  /** Copying an old campaign: its recording gets a "Copied" tag, or (gone) an amber line asks for a new one. */
  copied?: { recordingId: string | null; recordingGone: boolean };
  onBack: () => void;
  onNext: () => void;
}) {
  const [rows, setRows] = useState<VoiceRecording[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const player = useOnePlayer();
  const { selectedId, preselectedRecording, onSelect } = p;

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.recordings()
      .then((r) => { if (!cancelled) setRows(r); })
      .catch((err) => { if (!cancelled) setLoadError(errText(err)); });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!selectedId && preselectedRecording) onSelect(preselectedRecording.id);
  }, [selectedId, preselectedRecording, onSelect]);

  // The preselected recording is shown even before (or without) the list loading it.
  const list = rows && preselectedRecording && !rows.some((r) => r.id === preselectedRecording.id)
    ? [preselectedRecording, ...rows]
    : rows;

  async function upload(f: File) {
    setUploadError(null);
    if (f.size > MAX_AUDIO_BYTES) {
      setUploadError("This recording is bigger than 5 MB. Please choose a smaller .wav or .mp3 file.");
      return;
    }
    setUploading(true);
    try {
      const rec = await voiceCampaigns.uploadRecording(f);
      setRows((cur) => [rec, ...(cur ?? []).filter((x) => x.id !== rec.id)]);
      onSelect(rec.id);
      setCheckError(null);
    } catch (err) {
      setUploadError(errText(err));
    } finally {
      setUploading(false);
    }
  }

  function next() {
    if (p.start?.problem) return setCheckError(p.start.problem);
    if (!p.start?.hideRecording && !p.selectedId) return setCheckError("Pick a recording, or upload a new one.");
    if (!p.name.trim()) return setCheckError("Give this campaign a name.");
    setCheckError(null);
    p.onNext();
  }

  function row(r: VoiceRecording) {
    const checked = p.selectedId === r.id;
    const playing = player.playingId === r.id;
    const date = new Date(r.created_at).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
    const detail = [clockText(r.audio_seconds), `uploaded ${date}`].filter(Boolean).join(" · ");
    return (
      <li key={r.id}>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => player.toggle(r)}
            aria-label={`${playing ? "Pause" : "Play"} ${r.name}`}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary-200 bg-primary-50 text-primary-700 hover:bg-primary-100"
          >
            {playing ? <Pause size={13} /> : <Play size={13} className="translate-x-px" />}
          </button>
          <label
            className={cn(
              "flex min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-xl border px-4 py-2.5 transition-colors",
              checked ? "border-primary bg-primary-50" : "border-gray-200 hover:bg-surface-low",
            )}
          >
            <input
              type="radio"
              name="bulk-calls-recording"
              value={r.id}
              checked={checked}
              onChange={() => { onSelect(r.id); setCheckError(null); }}
              className="h-4 w-4 shrink-0 accent-primary"
            />
            <span className="min-w-0">
              <span className="flex items-center gap-2">
                <span className="truncate font-label text-sm font-semibold text-on-surface">{r.name}</span>
                {p.copied?.recordingId === r.id && <CopiedTag />}
              </span>
              <span className="block font-body text-xs text-gray-500">{detail}</span>
            </span>
          </label>
        </div>
        {player.playError?.id === r.id && <p role="alert" className="mt-1 pl-10 font-body text-sm text-red-600">{player.playError.text}</p>}
      </li>
    );
  }

  return (
    <StepCard step={2} title={p.start?.title ?? "Which recording should they hear?"}>
      {p.start?.before}
      {!p.start?.hideRecording && (<>
      {p.start && <p className="mt-5 font-label text-sm font-semibold text-on-surface">{p.start.recordingLabel}</p>}
      {p.copied?.recordingGone && (
        <p role="status" className="mb-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 font-body text-sm text-amber-800">
          The old recording was deleted. Pick one below or upload a new one.
        </p>
      )}
      {loadError ? (
        <p className="font-body text-sm text-red-600">{loadError}</p>
      ) : !list ? (
        <p className="flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Loading your recordings…</p>
      ) : list.length === 0 ? (
        <p className="font-body text-sm text-gray-500">You have no saved recordings yet.</p>
      ) : (
        <ul className="space-y-2">{list.map(row)}</ul>
      )}

      <input
        ref={fileRef}
        type="file"
        accept=".wav,.mp3,audio/wav,audio/x-wav,audio/mpeg"
        className="hidden"
        aria-label="Choose a recording file"
        onChange={(e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (f && !uploading) void upload(f);
        }}
      />
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button type="button" onClick={() => fileRef.current?.click()} disabled={uploading} className="inline-flex items-center gap-2 rounded-xl border border-gray-200 px-4 py-2 font-label text-sm font-semibold text-on-surface hover:bg-surface-low disabled:opacity-50">
          {uploading ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />}
          {uploading ? "Uploading…" : "Upload a new recording"}
        </button>
        <span className="font-body text-xs text-gray-500">.wav or .mp3, up to 5 MB</span>
      </div>
      {uploadError && <p role="alert" className="mt-2 font-body text-sm text-red-600">{uploadError}</p>}
      </>)}

      <div className="mt-3 space-y-1 font-body text-xs text-gray-500">
        {!p.start?.hideRecording && <p>Your recording must end by asking them to press 1 if interested.</p>}
        {p.callerId && <p>They see your number: {p.callerId}</p>}
      </div>

      <label className="mt-5 block font-label text-sm font-semibold text-on-surface" htmlFor="bulk-calls-name">Campaign name</label>
      <input
        id="bulk-calls-name"
        value={p.name}
        onChange={(e) => { p.onName(e.target.value); setCheckError(null); }}
        maxLength={80}
        placeholder="New year offer"
        className="mt-1.5 w-full rounded-xl border-0 bg-surface-low px-4 py-3 font-body text-sm text-on-surface outline-none focus:ring-2 focus:ring-primary"
      />
      {p.copied && <p className="mt-1.5 font-body text-xs text-gray-500">Give it a new name: this is a separate campaign with its own results.</p>}

      {checkError && <p role="alert" className="mt-3 font-body text-sm text-red-600">{checkError}</p>}
      <div className="mt-5 flex justify-between">
        <button type="button" onClick={p.onBack} className={backBtn}>Back</button>
        <button type="button" onClick={next} disabled={uploading} className={primaryBtn}>Next</button>
      </div>
    </StepCard>
  );
}
