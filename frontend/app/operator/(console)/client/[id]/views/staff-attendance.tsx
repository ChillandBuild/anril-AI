"use client";
import { useCallback, useEffect, useState } from "react";
import { Loader2, UserCheck } from "lucide-react";
import { toast } from "sonner";
import { api, type OperatorStaffAttendance } from "@/lib/api";
import { OperatorToggle } from "../../../components/operator-toggle";

const INPUT_CLASS =
  "w-full rounded-xl border border-border bg-white px-3 py-2 text-sm text-ink outline-none transition-colors focus:border-primary disabled:opacity-60";

/** Operator-only Staff Attendance switch for one client: on/off and the WhatsApp number their staff write to. */
export function StaffAttendanceView({ tenantId }: { tenantId: string }) {
  const [data, setData] = useState<OperatorStaffAttendance | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [numberId, setNumberId] = useState("");
  const [ownerWhatsapp, setOwnerWhatsapp] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await api.operator.getStaffAttendance(tenantId);
      setData(res);
      setEnabled(res.enabled);
      setNumberId(res.phone_number_id ?? "");
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load Staff Attendance");
    }
  }, [tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await api.operator.updateStaffAttendance(tenantId, {
        enabled,
        phone_number_id: numberId || null,
        owner_whatsapp: ownerWhatsapp.trim() || null,
      });
      toast.success(enabled ? "Staff Attendance is on" : "Staff Attendance is off");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save Staff Attendance");
    } finally {
      setSaving(false);
    }
  }

  const blocked = data?.numbers.filter((n) => n.blocked) ?? [];
  const dirty = data !== null && (enabled !== data.enabled || (enabled && numberId !== (data.phone_number_id ?? "")));

  return (
    <div>
      <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink">
        <UserCheck size={16} className="text-ink-muted" />
        Staff Attendance
      </h3>
      {error && (
        <div className="mb-3 flex items-center justify-between rounded-xl border border-danger/20 bg-red-50 p-3 text-sm text-danger">
          {error}
          <button type="button" onClick={() => void load()} className="ml-2 text-xs underline">reload</button>
        </div>
      )}
      {!data && !error && (
        <div className="flex items-center gap-2 rounded-card border border-border bg-white p-4 text-xs text-ink-muted shadow-sm">
          <Loader2 size={14} className="animate-spin" /> Loading Staff Attendance
        </div>
      )}
      {data && (
        <div className="space-y-4 rounded-card border border-border bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between gap-4">
            <div className="min-w-0">
              <p className="text-sm font-semibold text-ink">Staff Attendance</p>
              <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
                Check-in, leave and salary for all their staff on WhatsApp. Separate from the telecallers&apos; attendance under Team.
                Switching it off keeps their data. Its WhatsApp templates are sent for approval from the client&apos;s Templates › Set up templates.
              </p>
            </div>
            <OperatorToggle
              checked={enabled}
              onChange={setEnabled}
              disabled={saving || (!data.ready && !enabled)}
              aria-label="Staff Attendance on or off"
            />
          </div>
          {!data.ready && (
            <p className="rounded-xl bg-surface-mid p-3 text-xs text-ink-secondary">
              Not set up on the server yet: DATABASE_URL and the attendance tables (migration 416) are needed.
            </p>
          )}
          {enabled && (
            <div className="grid gap-3 md:grid-cols-2">
              <label className="block">
                <span className="mb-1.5 block text-xs font-medium text-ink-muted">Attendance WhatsApp number</span>
                <select value={numberId} onChange={(e) => setNumberId(e.target.value)} disabled={saving} className={INPUT_CLASS}>
                  <option value="">Pick a number</option>
                  {data.numbers.map((n) => (
                    <option key={n.phone_number_id} value={n.phone_number_id} disabled={Boolean(n.blocked)}>
                      {[n.number ?? n.phone_number_id, n.display_name].filter(Boolean).join(" · ")}
                    </option>
                  ))}
                </select>
                <span className="mt-1 block text-[11px] text-ink-muted">
                  Only attendance uses it: messages to it never become leads and Anril never answers them.
                </span>
              </label>
              {!data.made_before && (
                <label className="block">
                  <span className="mb-1.5 block text-xs font-medium text-ink-muted">Owner&apos;s WhatsApp number</span>
                  <input
                    type="text"
                    inputMode="tel"
                    value={ownerWhatsapp}
                    onChange={(e) => setOwnerWhatsapp(e.target.value)}
                    disabled={saving}
                    placeholder="919876543210"
                    className={INPUT_CLASS}
                  />
                  <span className="mt-1 block text-[11px] text-ink-muted">
                    Gets the daily summary, alerts and leave requests. The owner can change it later in Attendance.
                  </span>
                </label>
              )}
            </div>
          )}
          {enabled && blocked.length > 0 && (
            <ul className="space-y-1 text-[11px] text-ink-muted">
              {blocked.map((n) => (
                <li key={n.phone_number_id}>{n.number ?? n.phone_number_id}: {n.blocked}</li>
              ))}
            </ul>
          )}
          <button
            type="button"
            onClick={() => void save()}
            disabled={saving || !dirty}
            className="inline-flex h-10 items-center justify-center rounded-xl bg-primary px-4 text-sm font-semibold text-white transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:bg-surface-mid disabled:text-ink-muted"
          >
            {saving ? <Loader2 size={16} className="animate-spin" /> : "Save"}
          </button>
        </div>
      )}
    </div>
  );
}
