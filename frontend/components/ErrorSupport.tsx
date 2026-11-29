"use client";
import { useEffect, useState } from "react";
import { reportClientError } from "@/lib/connectionStatusApi";


/** "11 Dec 2026, 3:42 pm IST" — when the error page was shown, so support can find the report. */
export function istStamp(at: Date): string {
  const text = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit", hour12: true,
  }).format(at);
  return `${text} IST`;
}

/** The by-itself report on mount, the "Tell Anril support" button and the code line under it, for both error pages. */
export function ErrorSupport({ digest, code }: { digest: string | undefined; code: string | null }) {
  const [when] = useState(() => new Date());
  const [state, setState] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  const [autoSent, setAutoSent] = useState(false);

  // v9.2 #24: tell Anril support by itself (code and page only), once per browser session.
  useEffect(() => {
    let live = true;
    void reportClientError(digest, window.location.pathname).then((r) => { if (live && r === "sent") setAutoSent(true); });
    return () => { live = false; };
  }, [digest]);

  async function tell() {
    setState("sending");
    const result = await reportClientError(digest, window.location.pathname, { force: true });
    setState(result === "sent" ? "sent" : "failed");
  }

  return (
    <div className="mt-3 flex max-w-md flex-col items-center gap-2">
      <button
        type="button"
        onClick={tell}
        disabled={state === "sending" || state === "sent"}
        className="rounded-2xl border border-[#0A1528]/20 bg-white px-5 py-2.5 text-sm font-bold text-[#0A1528] hover:bg-[#F8FAFC] disabled:opacity-60"
      >
        {state === "sending" ? "Sending…" : "Tell Anril support"}
      </button>
      {state === "sent" && <p role="status" className="text-sm font-semibold text-emerald-700">Sent, thank you</p>}
      {state === "failed" && (
        <p role="status" className="text-sm text-rose-700">Couldn&apos;t send. Please {code ? "share the code below with" : "tell"} Anril support.</p>
      )}
      {code && (
        <p className="break-words text-xs text-[#556274]">
          Error code for support: <span className="font-mono">{code}</span> · {istStamp(when)}{autoSent ? " (sent to us by itself)" : ""}
        </p>
      )}
    </div>
  );
}
