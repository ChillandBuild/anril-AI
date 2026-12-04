"use client";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { API_URL, getAuthHeaders } from "@/lib/api";

/** The authenticated file path for a chat message (photo, video, document, voice note). */
function mediaPath(leadId: string, messageId: string): string {
  return `/api/v1/leads/${leadId}/messages/${messageId}/media`;
}

/** The file itself; throws with the server's reason (e.g. "No longer available.") when it can't be had. */
export async function fetchMedia(leadId: string, messageId: string, download = false): Promise<Blob> {
  const res = await fetch(`${API_URL}${mediaPath(leadId, messageId)}${download ? "?download=1" : ""}`,
    { headers: await getAuthHeaders() });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new MediaError(typeof body?.detail === "string" ? body.detail : "Couldn't open this file.", res.status);
  }
  return res.blob();
}

class MediaError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

/** A failed Open / Download. "WhatsApp is sending this file slowly" is a wait, not a failure: a calm note. */
export function showMediaError(e: unknown, fallback: string): void {
  if (e instanceof MediaError && e.status === 504) toast(e.message);
  else toast.error(e instanceof Error ? e.message : fallback);
}

/** WhatsApp's file server can be slow: the server answers 504 and keeps downloading, so try again. */
const SLOW_RETRY_MS = 15_000;
const SLOW_RETRIES = 4;

export type MediaState = { src: string | null; error: string | null };

/** Loads a chat file as an object URL once `enabled` turns true (the bubble scrolled into view).
 *  The URL is released when the bubble goes away. */
export function useMessageMedia(leadId: string, messageId: string, enabled: boolean): MediaState {
  const [state, setState] = useState<MediaState>({ src: null, error: null });

  useEffect(() => {
    if (!enabled) return;
    let url: string | null = null;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = (triesLeft: number) => fetchMedia(leadId, messageId)
      .then((blob) => {
        url = URL.createObjectURL(blob);
        if (alive) setState({ src: url, error: null });
        else URL.revokeObjectURL(url);
      })
      .catch((e: Error) => {
        if (!alive) return;
        if (e instanceof MediaError && e.status === 504 && triesLeft > 0) {
          timer = setTimeout(() => load(triesLeft - 1), SLOW_RETRY_MS);  // still loading meanwhile
        } else {
          setState({ src: null, error: e.message });
        }
      });
    load(SLOW_RETRIES);
    return () => {
      alive = false;
      clearTimeout(timer);
      if (url) URL.revokeObjectURL(url);
    };
  }, [leadId, messageId, enabled]);

  return state;
}

/** Saves the file under its real name. Not reportsApi.downloadFile: that drops the status, which
 *  showMediaError needs to tell "WhatsApp is slow, try again" from a real failure. */
export async function downloadMessageMedia(leadId: string, messageId: string, filename: string): Promise<void> {
  const url = URL.createObjectURL(await fetchMedia(leadId, messageId, true));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** What kind of document a file is, for its badge: PDF, Word, Excel, PowerPoint or the extension. */
export function docKind(mime: string | null | undefined, filename: string | null | undefined): {
  label: string; tone: "red" | "blue" | "green" | "orange" | "slate";
} {
  const m = (mime || "").toLowerCase();
  const ext = (filename || "").split(".").pop()?.toLowerCase() || "";
  if (m === "application/pdf" || ext === "pdf") return { label: "PDF", tone: "red" };
  if (m.includes("word") || ext === "doc" || ext === "docx") return { label: "Word", tone: "blue" };
  if (m.includes("sheet") || m.includes("excel") || ["xls", "xlsx", "csv"].includes(ext)) return { label: ext === "csv" ? "CSV" : "Excel", tone: "green" };
  if (m.includes("presentation") || m.includes("powerpoint") || ["ppt", "pptx"].includes(ext)) return { label: "PowerPoint", tone: "orange" };
  return { label: (ext && ext.length <= 5 ? ext : "File").toUpperCase(), tone: "slate" };
}
