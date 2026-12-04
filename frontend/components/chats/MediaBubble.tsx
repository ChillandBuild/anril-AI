"use client";
import { useCallback, useState } from "react";
import { Download, ExternalLink, FileText, ImageOff, Loader2, Play, Sparkles } from "lucide-react";
import type { Message } from "@/lib/api";
import { cn } from "@/lib/utils";
import { docKind, downloadMessageMedia, fetchMedia, showMediaError, useMessageMedia } from "@/lib/useMessageMedia";
import { useNearScreen } from "@/hooks/useNearScreen";
import { fileSizeText } from "@/components/agents/knowledgeRows";
import { MediaViewer } from "./MediaViewer";

const TONE: Record<string, string> = {
  red: "bg-red-500", blue: "bg-blue-600", green: "bg-emerald-600", orange: "bg-orange-500", slate: "bg-slate-500",
};

function fallbackName(msg: Message): string {
  const ext = (msg.media_mime_type || "").split("/")[1]?.split(";")[0] || "";
  const base = msg.media_type === "image" ? "photo" : msg.media_type === "video" ? "video" : "file";
  return ext && ext.length <= 5 ? `${base}.${ext === "jpeg" ? "jpg" : ext}` : base;
}

/** A small round Download button laid over a photo or video corner. */
function CornerDownload({ busy, onClick }: { busy: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={(e) => { e.stopPropagation(); onClick(); }}
      disabled={busy}
      aria-label="Download"
      title="Download"
      className="absolute right-2 top-2 inline-flex h-8 w-8 items-center justify-center rounded-full bg-black/45 text-white opacity-0 shadow transition hover:bg-black/60 focus-visible:opacity-100 group-hover:opacity-100 max-lg:opacity-100 disabled:opacity-60"
    >
      {busy ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
    </button>
  );
}

function Gone({ onDark, label }: { onDark: boolean; label: string }) {
  return (
    <div className={cn(
      "flex w-[240px] max-w-full items-center gap-2.5 rounded-xl border border-dashed px-3 py-2.5",
      onDark ? "border-white/30 bg-white/10 text-white/80" : "border-[#dbe2ea] bg-slate-50 text-[#64748b]",
    )}>
      <ImageOff size={18} className="shrink-0" />
      <span className="text-xs leading-snug">{label}</span>
    </div>
  );
}

/** A photo, video, sticker or document in the chat: shown, playable and downloadable, like WhatsApp. */
export function MediaBubble({ msg, onDark }: { msg: Message; onDark: boolean }) {
  const kind = msg.media_type;
  const publicUrl = msg.media_url?.startsWith("http") ? msg.media_url : null;
  const ours = Boolean(msg.media_url?.startsWith("meta:") || msg.media_url?.startsWith("store:"));
  const name = msg.media_filename || fallbackName(msg);
  const [boxRef, near] = useNearScreen<HTMLDivElement>();
  const wantsPreview = kind === "image" || kind === "sticker" || kind === "video";
  const media = useMessageMedia(msg.lead_id, msg.id, ours && wantsPreview && near);
  const src = publicUrl || media.src;
  const [viewing, setViewing] = useState(false);
  const [busy, setBusy] = useState(false);
  const caption = msg.content && !msg.content.startsWith("[") ? msg.content : undefined;

  const download = useCallback(async () => {
    if (publicUrl) { window.open(publicUrl, "_blank", "noopener,noreferrer"); return; }
    setBusy(true);
    try { await downloadMessageMedia(msg.lead_id, msg.id, name); }
    catch (e) { showMediaError(e, "Couldn't download this file."); }
    finally { setBusy(false); }
  }, [publicUrl, msg.lead_id, msg.id, name]);

  const openPdf = useCallback(async () => {
    setBusy(true);
    const tab = window.open("", "_blank");
    try {
      const url = URL.createObjectURL(new Blob([await fetchMedia(msg.lead_id, msg.id)], { type: "application/pdf" }));
      if (tab) tab.location.href = url; else window.open(url, "_blank");
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      tab?.close();
      showMediaError(e, "Couldn't open this file.");
    } finally { setBusy(false); }
  }, [msg.lead_id, msg.id]);

  if (!kind || kind === "audio") return null;
  if (!publicUrl && !ours) return <Gone onDark={onDark} label="This file wasn't saved." />;

  let body: React.ReactNode;
  if (media.error) {
    body = <Gone onDark={onDark} label={media.error} />;
  } else if (kind === "image" || kind === "sticker") {
    const sticker = kind === "sticker";
    body = !src ? (
        <div className={cn("animate-pulse rounded-xl", sticker ? "h-[120px] w-[120px]" : "h-[180px] w-[240px] max-w-full",
          onDark ? "bg-white/15" : "bg-slate-100")} />
      ) : sticker ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={src} alt="Sticker" className="h-[120px] w-[120px] object-contain" />
      ) : (
        <button type="button" onClick={() => setViewing(true)} className="group relative block overflow-hidden rounded-xl" aria-label="Open photo">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={src} alt={caption || "Photo"} className="block max-h-[320px] w-auto max-w-[260px] object-cover transition group-hover:brightness-95" />
          <CornerDownload busy={busy} onClick={download} />
        </button>
      );
  } else if (kind === "video") {
    body = !src ? (
        <div className="flex h-[160px] w-[260px] max-w-full animate-pulse items-center justify-center rounded-xl bg-slate-800/80">
          <Play size={28} className="text-white/70" fill="currentColor" />
        </div>
      ) : (
        <div className="group relative overflow-hidden rounded-xl bg-black">
          <video src={src} controls preload="metadata" playsInline className="block max-h-[320px] w-[260px] max-w-full" />
          <CornerDownload busy={busy} onClick={download} />
        </div>
      );
  } else {
    const k = docKind(msg.media_mime_type, msg.media_filename);
    const meta = [k.label, msg.media_size_bytes ? fileSizeText(msg.media_size_bytes) : ""].filter(Boolean).join(" · ");
    const isPdf = k.label === "PDF";
    body = (
      <div className={cn(
        "flex w-[260px] max-w-full items-center gap-3 rounded-xl border p-2.5",
        onDark ? "border-white/20 bg-white/10" : "border-[#e6ebf1] bg-slate-50",
      )}>
        <div className={cn("flex h-10 w-9 shrink-0 flex-col items-center justify-center rounded-md text-white shadow-sm", TONE[k.tone])}>
          <FileText size={14} />
          <span className="mt-0.5 text-[8px] font-bold leading-none tracking-wide">{k.label.slice(0, 4)}</span>
        </div>
        <div className="min-w-0 flex-1">
          <p className={cn("truncate text-[12.5px] font-semibold", onDark ? "text-white" : "text-[#0A1528]")} title={name}>{name}</p>
          <p className={cn("text-[11px]", onDark ? "text-white/70" : "text-[#64748b]")}>{meta}</p>
        </div>
        {isPdf && !publicUrl && (
          <button type="button" onClick={openPdf} disabled={busy} title="Open" aria-label="Open"
            className={cn("inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition disabled:opacity-60",
              onDark ? "text-white hover:bg-white/15" : "text-[#475569] hover:bg-white")}>
            <ExternalLink size={15} />
          </button>
        )}
        <button type="button" onClick={download} disabled={busy} title="Download" aria-label="Download"
          className={cn("inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition disabled:opacity-60",
            onDark ? "bg-white/15 text-white hover:bg-white/25" : "bg-primary/10 text-primary hover:bg-primary/15")}>
          {busy ? <Loader2 size={15} className="animate-spin" /> : <Download size={15} />}
        </button>
      </div>
    );
  }

  return (
    <div ref={boxRef} className="mb-1">
      {body}
      {msg.media_note && (
        <p className={cn("mt-1.5 flex max-w-[260px] gap-1 text-[11px] leading-snug", onDark ? "text-white/75" : "text-[#64748b]")}>
          <Sparkles size={11} className="mt-[2px] shrink-0" />
          <span><span className="font-semibold">What Anril saw:</span> {msg.media_note}</span>
        </p>
      )}
      {viewing && src && (
        <MediaViewer src={src} alt={caption || "Photo"} caption={caption} downloading={busy}
          onDownload={download} onClose={() => setViewing(false)} />
      )}
    </div>
  );
}
