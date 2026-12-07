"use client";
import { useState } from "react";
import { Loader2, PhoneForwarded } from "lucide-react";
import { testPhoneProblem } from "@/lib/bulkCallsActions";
import { callingHoursSentence, errText } from "@/lib/voiceCampaigns";

/** "Hear it first": ring one number with exactly these settings before ringing everyone. It is a real call, made
 * as a one-person campaign, so calling hours, limits and billing apply as usual. */
export function BulkCallsTestCall({ paused, disabled, callingHours, send }: {
  /** Calls are paused on Anril's side: a test would only ring whenever that is fixed, so it is not offered. */
  paused: boolean;
  disabled: boolean;
  callingHours?: string | null;
  send: (phone: string) => Promise<void>;
}) {
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sentTo, setSentTo] = useState<string | null>(null);

  const blocked = paused || busy || disabled || !phone.trim();

  async function go() {
    const problem = testPhoneProblem(phone);
    if (problem) { setError(problem); return; }
    setBusy(true);
    setError(null);
    setSentTo(null);
    try {
      await send(phone.trim());
      setSentTo(phone.trim());
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-5 rounded-xl border border-gray-100 bg-surface-low p-4">
      <p className="font-label text-sm font-semibold text-on-surface">Hear it first (optional)</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input type="tel" aria-label="Number for the test call" placeholder="Your mobile number" value={phone} maxLength={20} onChange={(e) => setPhone(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !blocked) void go(); }} className="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-3 py-2 font-body text-sm text-on-surface sm:max-w-xs" />
        <button type="button" onClick={() => void go()} disabled={blocked} className="inline-flex items-center gap-2 rounded-lg border border-primary-200 bg-white px-4 py-2 font-label text-sm font-semibold text-primary-700 hover:bg-primary-50 disabled:opacity-50">
          {busy ? <Loader2 size={14} className="animate-spin" /> : <PhoneForwarded size={14} />} Call this number
        </button>
      </div>
      <p className="mt-2 font-body text-xs text-gray-500">
        {paused
          ? "Calls are paused on Anril's side right now, so a test cannot ring."
          : "A real call, charged like any other. Pressing 1 does what it would for a customer."}
      </p>
      {sentTo && <p role="status" className="mt-2 font-body text-sm text-green-700">Test call to {sentTo} is queued. {callingHoursSentence(callingHours, "go_out")} It is listed with your campaigns as &quot;Test: …&quot;.</p>}
      {error && <p role="alert" className="mt-2 font-body text-sm text-red-600">{error}</p>}
    </div>
  );
}
