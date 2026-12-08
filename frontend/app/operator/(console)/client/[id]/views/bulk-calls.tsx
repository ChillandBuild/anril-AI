"use client";
import { useCallback, useEffect, useState } from "react";
import { Loader2, PhoneOutgoing } from "lucide-react";
import { toast } from "sonner";
import { api, type OperatorBulkCalls } from "@/lib/api";
import { OperatorToggle } from "../../../components/operator-toggle";

const INPUT_CLASS =
  "w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors focus:border-primary disabled:opacity-60";

function rupees(n: number): string {
  return `₹${n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function ms(n: number | null): string {
  return n === null ? "–" : `${n.toLocaleString("en-IN")} ms`;
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-surface-mid px-3 py-2">
      <p className="text-[11px] text-ink-muted">{label}</p>
      <p className="mt-0.5 text-sm font-semibold text-ink">{value}</p>
    </div>
  );
}

/** Operator-only Bulk Calls switch for one client: on/off, AI agent on/off, caller id, monthly caps, and this month's numbers. */
export function BulkCallsView({ tenantId }: { tenantId: string }) {
  const [data, setData] = useState<OperatorBulkCalls | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [aiEnabled, setAiEnabled] = useState(false);
  const [callerId, setCallerId] = useState("");
  const [answeredCap, setAnsweredCap] = useState("");
  const [aiCap, setAiCap] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await api.operator.getOperatorBulkCalls(tenantId);
      setData(res);
      setEnabled(res.enabled);
      setAiEnabled(res.ai_enabled);
      setCallerId(res.caller_id ?? "");
      setAnsweredCap(String(res.monthly_answered_cap));
      setAiCap(String(res.ai_monthly_minutes_cap));
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : "Could not load Bulk Calls");
    }
  }, [tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function save() {
    const cap = Number(answeredCap);
    const minutes = Number(aiCap);
    const inRange = (n: number) => Number.isInteger(n) && n >= 0 && n <= 100000;
    if (!inRange(cap) || !inRange(minutes)) {
      setSaveError("Caps must be whole numbers from 0 to 100000.");
      return;
    }
    setSaving(true);
    setSaveError(null);
    try {
      const saved = await api.operator.updateOperatorBulkCalls(tenantId, {
        enabled,
        caller_id: callerId.trim() || null,
        monthly_answered_cap: cap,
        ai_enabled: enabled && aiEnabled,
        ai_monthly_minutes_cap: minutes,
      });
      toast.success("Bulk Calls settings saved");
      if (saved.other_clients_on_number > 0) {
        toast.warning(
          `${saved.other_clients_on_number} other client${saved.other_clients_on_number === 1 ? " uses" : "s use"} this caller id. ` +
            "When someone calls it back, only people one of them already called can be matched; others hear nothing.",
        );
      }
      await load();
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "Could not save Bulk Calls settings");
    } finally {
      setSaving(false);
    }
  }

  const dirty =
    data !== null &&
    (enabled !== data.enabled ||
      aiEnabled !== data.ai_enabled ||
      callerId.trim() !== (data.caller_id ?? "") ||
      answeredCap !== String(data.monthly_answered_cap) ||
      aiCap !== String(data.ai_monthly_minutes_cap));

  return (
    <div>
      <h3 className="text-sm font-semibold text-ink mb-3 flex items-center gap-2">
        <PhoneOutgoing size={16} className="text-ink-muted" />
        Bulk Calls
      </h3>
      {loadError && (
        <div className="mb-3 flex items-center justify-between rounded-xl border border-danger/20 bg-red-50 p-3 text-sm text-danger">
          {loadError}
          <button type="button" onClick={() => void load()} className="ml-2 text-xs underline">retry</button>
        </div>
      )}
      {!data && !loadError && (
        <div className="flex items-center gap-2 rounded-card border border-border bg-white p-4 text-xs text-ink-muted shadow-sm">
          <Loader2 size={14} className="animate-spin" /> Loading Bulk Calls
        </div>
      )}
      {data && (
        <div className="space-y-4 rounded-card border border-border bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-ink">Bulk Calls</p>
              <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
                Lets this client place recorded-message phone calls to a list.
              </p>
            </div>
            <OperatorToggle
              checked={enabled}
              onChange={(next) => {
                setEnabled(next);
                if (!next) setAiEnabled(false);
              }}
              disabled={saving}
              aria-label="Bulk Calls on or off"
            />
          </div>
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-ink">AI agent</p>
              <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
                Lets Anril talk to people on the call. Needs Bulk Calls on.
              </p>
            </div>
            <OperatorToggle
              checked={enabled && aiEnabled}
              onChange={setAiEnabled}
              disabled={saving || !enabled}
              aria-label="AI agent on or off"
            />
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            <label className="block">
              <span className="mb-1.5 block text-xs font-medium text-ink-muted">Caller id</span>
              <input
                type="text"
                inputMode="numeric"
                value={callerId}
                onChange={(e) => setCallerId(e.target.value)}
                disabled={saving}
                placeholder="917948568665"
                className={INPUT_CLASS}
              />
              <span className="mt-1 block text-[11px] text-ink-muted">Full number with country code.</span>
            </label>
            <label className="block">
              <span className="mb-1.5 block text-xs font-medium text-ink-muted">Answered calls per month</span>
              <input
                type="number"
                inputMode="numeric"
                min={0}
                max={100000}
                value={answeredCap}
                onChange={(e) => setAnsweredCap(e.target.value)}
                disabled={saving}
                className={INPUT_CLASS}
              />
            </label>
            <label className="block">
              <span className="mb-1.5 block text-xs font-medium text-ink-muted">AI minutes per month</span>
              <input
                type="number"
                inputMode="numeric"
                min={0}
                max={100000}
                value={aiCap}
                onChange={(e) => setAiCap(e.target.value)}
                disabled={saving}
                className={INPUT_CLASS}
              />
            </label>
          </div>
          {saveError && (
            <div className="flex items-center justify-between rounded-xl border border-danger/20 bg-red-50 p-3 text-sm text-danger">
              {saveError}
              <button type="button" onClick={() => setSaveError(null)} className="ml-2 text-xs underline">dismiss</button>
            </div>
          )}
          <button
            type="button"
            onClick={() => void save()}
            disabled={saving || !dirty}
            className="inline-flex h-10 items-center justify-center rounded-xl bg-primary px-4 text-sm font-semibold text-white transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:bg-surface-mid disabled:text-ink-muted"
          >
            {saving ? <Loader2 size={16} className="animate-spin" /> : "Save"}
          </button>

          <div className="border-t border-border pt-4">
            <p className="mb-2 text-xs font-medium text-ink-muted">This month</p>
            <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
              <Stat label="Answered calls" value={`${data.usage.answered.toLocaleString("en-IN")} of ${data.monthly_answered_cap.toLocaleString("en-IN")}`} />
              <Stat label="Calls cost" value={rupees(data.usage.rupees)} />
            </div>
            <p className="mb-2 mt-4 text-xs font-medium text-ink-muted">AI agent</p>
            <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
              <Stat label="AI calls" value={data.ai_meter.calls.toLocaleString("en-IN")} />
              <Stat label="AI minutes" value={`${data.ai_meter.minutes.toLocaleString("en-IN")} of ${data.ai_monthly_minutes_cap.toLocaleString("en-IN")}`} />
              <Stat label="AI provider (estimated)" value={rupees(data.ai_meter.provider_rupees)} />
              <Stat label="Phone line" value={rupees(data.ai_meter.line_rupees)} />
              <Stat label="Interested" value={String(data.ai_meter.outcomes.interested)} />
              <Stat label="Not interested" value={String(data.ai_meter.outcomes.not_interested)} />
              <Stat label="Handed to a telecaller" value={String(data.ai_meter.outcomes.handed_over)} />
              <Stat label="Order notes" value={String(data.ai_meter.outcomes.order_notes)} />
              <Stat label="Failed" value={String(data.ai_meter.outcomes.failed)} />
              <Stat label="Average reply" value={ms(data.ai_meter.quality.reply_ms_avg)} />
              <Stat label="Slowest reply" value={ms(data.ai_meter.quality.reply_ms_max)} />
              <Stat label="Interruptions" value={String(data.ai_meter.quality.interruptions)} />
              <Stat label="Hung up mid-sentence" value={String(data.ai_meter.quality.cut_off)} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
