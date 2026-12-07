"use client";
import { useEffect } from "react";
import { RefreshCw, AlertTriangle } from "lucide-react";
import { errorCode } from "@/components/first-setup/helpers";
import { ErrorSupport } from "@/components/ErrorSupport";
import { isStaleCodeError, reloadOnceForUpdate } from "@/lib/staleCode";

export default function DashboardError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  // A tab still running the code from before an update can't load this page: reload once to get the new
  // version (a second failure within a minute shows the Reload button instead, never a loop).
  const stale = isStaleCodeError(error);

  useEffect(() => {
    console.error("Dashboard render error:", error);
    if (!stale) return;
    try {
      reloadOnceForUpdate(window.sessionStorage, () => window.location.reload());
    } catch {
      // storage unavailable: the Reload button below still works
    }
  }, [error, stale]);

  const isNetwork =
    /reach server|failed to fetch|networkerror|load failed/i.test(error?.message || "");

  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh] px-6 text-center">
      <div className="w-14 h-14 rounded-2xl bg-rose-100 text-rose-600 flex items-center justify-center mb-5">
        <AlertTriangle size={26} />
      </div>
      <h2 className="font-display text-xl font-extrabold text-[#0A1528] tracking-tight">
        {stale ? "Anril was just updated" : isNetwork ? "Can't reach the server" : "This page didn't load"}
      </h2>
      <p className="font-body text-sm text-[#475569] max-w-md mt-2 leading-relaxed">
        {stale
          ? "Reload the page to get the new version. Nothing you saved is lost."
          : isNetwork
            ? "The backend may be waking up or briefly unavailable. Your data is safe — give it a few seconds and retry."
            : "Nothing you saved is lost."}
      </p>
      <button
        onClick={stale ? () => window.location.reload() : reset}
        className="mt-6 flex items-center gap-2 px-5 py-2.5 bg-primary hover:bg-primary-dark text-white rounded-2xl font-label text-sm font-bold transition-all shadow-sm hover:scale-[1.02] active:scale-[0.98]"
      >
        <RefreshCw size={15} />
        {stale ? "Reload" : "Try again"}
      </button>
      <ErrorSupport digest={error?.digest} code={errorCode(error?.digest)} />
    </div>
  );
}
