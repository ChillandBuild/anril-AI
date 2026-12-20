"use client";
import { useEffect, useState } from "react";
import useSWR from "swr";
import { BTN_PRIMARY, BTN_SECONDARY, Field, INPUT_CLS, Notice, Sheet, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi } from "@/lib/journeysApi";
import { historyText } from "./journeysLogic";

const POLL_MS = 10_000;
const POLL_FOR_MS = 10 * 60_000;

/** Send the saved journey to one number: every wait becomes 1 minute, the steps show here as they go. */
export function TestSheet({ journeyId, onClose }: { journeyId: string; onClose: () => void }) {
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [polling, setPolling] = useState(false);

  useEffect(() => {
    if (!runId) return;
    setPolling(true);
    const t = setTimeout(() => setPolling(false), POLL_FOR_MS);
    return () => clearTimeout(t);
  }, [runId]);

  const { data: runs } = useSWR(runId ? ["journeys/runs", journeyId] : null, () => journeysApi.runs(journeyId), {
    refreshInterval: (latest) => {
      const run = latest?.find((r) => r.id === runId);
      return polling && (!run || run.status === "running") ? POLL_MS : 0;
    },
  });
  const run = runs?.find((r) => r.id === runId);

  async function start() {
    setBusy(true);
    setErr(null);
    try {
      const res = await journeysApi.test(journeyId, phone.trim());
      setRunId(res.run_id);
    } catch (e) {
      setErr(errorText(e, "Could not start the test. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Sheet
      title="Test on my number"
      onClose={onClose}
      footer={
        <>
          <button type="button" className={BTN_SECONDARY} onClick={onClose}>Close</button>
          {runId ? null : (
            <button type="button" className={BTN_PRIMARY} onClick={start} disabled={busy || phone.trim().length < 8}>
              {busy ? "Starting…" : "Start test"}
            </button>
          )}
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <Notice>Every wait becomes 1 minute. The name in templates shows as &quot;Test&quot;. Tests go out straight away: message hours, the daily limit and stop rules don&apos;t apply.</Notice>
        <Field label="WhatsApp number" htmlFor="journey-test-phone" hint="With country code, e.g. +91 98765 43210">
          <input id="journey-test-phone" type="tel" className={INPUT_CLS} value={phone} disabled={Boolean(runId)}
            onChange={(e) => setPhone(e.target.value)} />
        </Field>
        {err ? <Notice tone="red">{err}</Notice> : null}
        {runId ? (
          <div className="flex flex-col gap-2" aria-live="polite">
            <p className="text-sm font-bold text-ink">
              {run?.status === "finished" ? "Test finished" : run?.status === "stopped" ? `Test stopped${run.stop_words ? `: ${run.stop_words}` : ""}` : "Test running…"}
            </p>
            <ul className="flex flex-col gap-1 text-sm text-ink-secondary">
              {(run?.history ?? []).map((h) => (
                <li key={`${h.step_index}-${h.status}-${h.created_at}`}>{historyText(h)}</li>
              ))}
            </ul>
            {!polling && run?.status === "running" ? (
              <p className="text-xs text-ink-muted">Stopped checking after 10 minutes. See Who&apos;s in it below for the rest.</p>
            ) : null}
          </div>
        ) : null}
      </div>
    </Sheet>
  );
}
