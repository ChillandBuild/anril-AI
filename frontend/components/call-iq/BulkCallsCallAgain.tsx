"use client";
import { useEffect, useState } from "react";
import { Loader2, RotateCcw } from "lucide-react";
import { CALL_AGAIN_GROUPS, people, pickedTotal, type CallAgainGroup } from "@/lib/bulkCallsActions";
import { defaultScheduleValue, errText, scheduleIso, scheduleProblem, voiceCampaigns } from "@/lib/voiceCampaigns";
import { WhenToStart } from "./BulkCallsKeys";
import { backBtn, primaryBtn } from "./BulkCallsSteps";

/** "Call again": tick who, and the same campaign rings them. Example: New year, No answer (40) + Never called (15)
 * ticked -> "Call 55 people". The earlier calls stay in the results as their own round. */
export function BulkCallsCallAgain({ campaignId, callingHours, onDone, onClose }: {
  campaignId: string;
  callingHours: string;
  onDone: () => void;
  onClose: () => void;
}) {
  const [counts, setCounts] = useState<Record<CallAgainGroup, number> | null>(null);
  const [picked, setPicked] = useState<CallAgainGroup[]>(CALL_AGAIN_GROUPS.filter((g) => g.ticked).map((g) => g.id));
  const [when, setWhen] = useState<"now" | "later">("now");
  const [scheduleAt, setScheduleAt] = useState(defaultScheduleValue);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    voiceCampaigns.callAgainPreview(campaignId)
      .then((c) => { if (!cancelled) setCounts(c); })
      .catch((err) => { if (!cancelled) setError(errText(err)); });
    return () => { cancelled = true; };
  }, [campaignId]);

  const total = counts ? pickedTotal(counts, picked) : 0;

  async function go() {
    const timeProblem = when === "later" ? scheduleProblem(scheduleAt) : null;
    if (timeProblem) { setError(timeProblem); return; }
    setBusy(true);
    setError(null);
    try {
      const at = when === "later" ? scheduleIso(scheduleAt) : null;
      await voiceCampaigns.callAgain(campaignId, { groups: picked, ...(at ? { scheduled_for: at } : {}) });
      onDone();
    } catch (err) {
      setError(errText(err));
      setBusy(false);
    }
  }

  return (
    <div className="w-full rounded-xl border border-primary-100 bg-primary-50/40 p-4">
      <p className="font-label text-sm font-bold text-on-surface">Who should we call again?</p>
      {!counts ? (
        !error && <p className="mt-2 flex items-center gap-2 font-body text-sm text-gray-500"><Loader2 size={14} className="animate-spin" /> Counting people…</p>
      ) : (
        <>
          <div className="mt-2 flex flex-col gap-1.5">
            {CALL_AGAIN_GROUPS.map((g) => (
              <label key={g.id} className="flex items-center gap-2 font-body text-sm text-on-surface">
                <input
                  type="checkbox"
                  checked={picked.includes(g.id)}
                  disabled={busy}
                  onChange={(e) => setPicked((p) => (e.target.checked ? [...p, g.id] : p.filter((x) => x !== g.id)))}
                />
                {g.label} <span className="text-gray-500">({counts[g.id].toLocaleString("en-IN")})</span>
              </label>
            ))}
          </div>
          <p className="mt-2 font-body text-xs text-gray-500">Same recording and keys. People who asked you to stop are always left out.</p>
          <div className="mt-3">
            <WhenToStart when={when} onWhen={setWhen} at={scheduleAt} onAt={setScheduleAt} callingHours={callingHours} disabled={busy} />
          </div>
        </>
      )}
      {error && <p role="alert" className="mt-3 font-body text-sm text-red-600">{error}</p>}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={onClose} disabled={busy} className={backBtn}>Close</button>
        {counts && (
          <button type="button" onClick={() => void go()} disabled={busy || total === 0} className={primaryBtn}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <RotateCcw size={14} />}
            {total === 0 ? "Nobody to call" : `Call ${people(total)}`}
          </button>
        )}
      </div>
    </div>
  );
}
