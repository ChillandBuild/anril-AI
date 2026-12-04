"use client";
import { useEffect, useRef, useState } from "react";
import { Download, Mic, Play, Loader2 } from "lucide-react";
import { downloadMessageMedia, fetchMedia } from "@/lib/useMessageMedia";
import { cn } from "@/lib/utils";

/**
 * A voice note in the chat: "🎤 Voice note" with Play and Download, and under it what the AI heard
 * (the transcript it replied to). The sound is fetched only when Play is pressed.
 */
function audioExt(mime?: string | null): string {
  const m = (mime || "").split(";")[0].trim().toLowerCase();
  return { "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac",
    "audio/amr": "amr", "audio/wav": "wav", "audio/webm": "webm" }[m] || "ogg";
}

export function VoiceNote({
  leadId,
  messageId,
  heard,
  playable,
  onDark,
  mimeType,
}: {
  leadId: string;
  messageId: string;
  heard: string;
  playable: boolean;
  onDark: boolean;
  mimeType?: string | null;
}) {
  const [src, setSrc] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const audioRef = useRef<HTMLAudioElement>(null);

  useEffect(() => () => { if (src) URL.revokeObjectURL(src); }, [src]);
  useEffect(() => { if (src) audioRef.current?.play().catch(() => {}); }, [src]);

  async function load() {
    setBusy(true);
    setError(null);
    try {
      setSrc(URL.createObjectURL(await fetchMedia(leadId, messageId)));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't play this voice note.");
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    setSaving(true);
    try { await downloadMessageMedia(leadId, messageId, `voice-note.${audioExt(mimeType)}`); }
    catch (e) { setError(e instanceof Error ? e.message : "Couldn't download this voice note."); }
    finally { setSaving(false); }
  }

  const muted = onDark ? "text-white/75" : "text-[#64748b]";
  return (
    <div className="min-w-[200px] max-w-[300px]">
      <div className="flex items-center gap-2">
        <Mic size={15} className={onDark ? "text-white/85" : "text-primary"} aria-hidden />
        <span className="font-label text-sm font-semibold">Voice note</span>
        {playable && !src && (
          <button
            type="button"
            onClick={load}
            disabled={busy}
            className={cn(
              "ml-auto inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold transition disabled:opacity-60",
              onDark ? "bg-white/15 text-white hover:bg-white/25" : "bg-primary/10 text-primary hover:bg-primary/15",
            )}
          >
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} fill="currentColor" />}
            {busy ? "Getting it…" : "Play"}
          </button>
        )}
        {playable && (
          <button
            type="button"
            onClick={download}
            disabled={saving}
            aria-label="Download voice note"
            title="Download"
            className={cn(
              "inline-flex h-7 w-7 items-center justify-center rounded-full transition disabled:opacity-60",
              src && "ml-auto",
              onDark ? "text-white/85 hover:bg-white/15" : "text-[#64748b] hover:bg-slate-100",
            )}
          >
            {saving ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
          </button>
        )}
      </div>
      {src && <audio ref={audioRef} src={src} controls className="mt-2 h-9 w-full" />}
      {error && <p className={cn("mt-1 text-xs", onDark ? "text-white/80" : "text-warning")}>{error}</p>}
      {heard && (
        <p className={cn("mt-1.5 whitespace-pre-wrap text-xs", muted)}>
          <span className="font-semibold">AI heard:</span> “{heard}”
        </p>
      )}
    </div>
  );
}
