"use client";
import { useState } from "react";
import { ConfirmModal } from "@/components/ConfirmModal";
import { actionQuestion, type CampaignAction } from "@/lib/bulkCallsActions";
import { voiceCampaigns, type CampaignSummary } from "@/lib/voiceCampaigns";

const RUN: Record<CampaignAction, (id: string) => Promise<unknown>> = {
  stop: (id) => voiceCampaigns.stop(id),
  cancel: (id) => voiceCampaigns.stop(id),
  start: (id) => voiceCampaigns.start(id),
  discard: (id) => voiceCampaigns.discard(id),
};

/** Stop, Cancel, Start and Discard, each behind one "are you sure?" box. The list and the results page share it.
 * Render `modal` once, call ask() from a button, and onDone reloads after the server has done it. */
export function useCampaignAction(onDone: () => Promise<unknown> | void) {
  const [asking, setAsking] = useState<{ action: CampaignAction; c: CampaignSummary } | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    if (!asking) return;
    const { action, c } = asking;
    setBusyId(c.id);
    setError(null);
    try {
      await RUN[action](c.id);
      await onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong. Please try again.");
    } finally {
      setBusyId(null);
      setAsking(null);
    }
  }

  const question = asking && actionQuestion(asking.action, asking.c);
  const modal = question && (
    <ConfirmModal
      open
      onClose={() => { if (!busyId) setAsking(null); }}
      onConfirm={() => void run()}
      title={question.title}
      description={question.description}
      confirmLabel={question.confirmLabel}
      cancelLabel="Go back"
      tone={question.tone}
      loading={busyId !== null}
    />
  );

  return { ask: (action: CampaignAction, c: CampaignSummary) => { setError(null); setAsking({ action, c }); }, busyId, error, modal };
}
