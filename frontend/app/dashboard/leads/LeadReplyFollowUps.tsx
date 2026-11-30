"use client";

import { useEffect, useRef, useState } from "react";
import { Minus, Plus } from "lucide-react";
import { toast } from "sonner";
import { api, type CustomerGroup, type LeadReplyFollowUp, type LeadReplySettings, type WabaTemplate } from "@/lib/api";
import { SwitchPill } from "@/components/ui/controls";
import { stopFlagsFromParam } from "../inbound-leads/followUpStops";
import LeadReplyCard from "./LeadReplyCard";
import { newDraft, type FollowUpDraft } from "./leadReplyLogic";

const CELL = "flex flex-col gap-1.5 border-b border-border-subtle px-[18px] py-3 sm:border-b-0 sm:border-r last:border-0";
const CELL_TITLE = "font-label text-[11px] font-extrabold uppercase tracking-wider text-ink-muted";
const TIME_INPUT = "h-8 rounded-lg border border-border bg-white px-1.5 text-[13px] font-semibold focus:border-primary focus:outline-none disabled:opacity-50";

interface Row {
  key: string;
  /** null = a new follow-up that has not been saved. */
  fu: LeadReplyFollowUp | null;
  seed: FollowUpDraft;
}

const sameSettings = (a: LeadReplySettings, b: LeadReplySettings) =>
  a.quiet_enabled === b.quiet_enabled &&
  a.quiet_start === b.quiet_start &&
  a.quiet_end === b.quiet_end &&
  a.daily_cap === b.daily_cap;

export default function LeadReplyFollowUps({
  templates,
  canManage,
  initialGroupId,
  initialStops,
}: {
  templates: WabaTemplate[];
  canManage: boolean;
  initialGroupId?: string;
  initialStops?: string | null;
}) {
  const approved = templates.filter((t) => t.status === "APPROVED");
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [groups, setGroups] = useState<CustomerGroup[]>([]);
  const [groupsReady, setGroupsReady] = useState(false);
  const [saved, setSaved] = useState<LeadReplySettings | null>(null);
  const [settings, setSettings] = useState<LeadReplySettings | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);
  const counter = useRef(0);
  const seeded = useRef(false);
  const nextKey = () => `row-${counter.current++}`;

  useEffect(() => {
    api.leadReplyFollowUps
      .list()
      .then((res) => {
        setRows(res.data.map((fu) => ({ key: fu.id, fu, seed: newDraft() })));
        setSaved(res.settings);
        setSettings(res.settings);
      })
      .catch((err) => toast.error(err instanceof Error ? err.message : "Could not load the follow-ups"))
      .finally(() => setLoading(false));
    api.customerGroups
      .list()
      .then(setGroups)
      .catch(() => {})
      .finally(() => setGroupsReady(true));
  }, []);

  // "Start a follow-up" from Inbound leads: open a new draft at the top with that group picked, once.
  useEffect(() => {
    if (seeded.current || loading || !groupsReady || !canManage || !initialGroupId) return;
    seeded.current = true;
    const group = groups.find((g) => g.id === initialGroupId);
    const flags = stopFlagsFromParam(initialStops);
    const seed = newDraft({
      name: group?.name ?? "New follow-up",
      groupId: initialGroupId,
      stopBooked: flags.stop_on_booked,
      stopLost: flags.stop_on_lost,
    });
    setRows((prev) => [{ key: nextKey(), fu: null, seed }, ...prev]);
  }, [loading, groupsReady, canManage, initialGroupId, initialStops, groups]);

  const dirty = saved !== null && settings !== null && !sameSettings(saved, settings);
  const patchSettings = (p: Partial<LeadReplySettings>) => setSettings((s) => (s ? { ...s, ...p } : s));

  async function saveSettings() {
    if (!settings || savingSettings) return;
    setSavingSettings(true);
    try {
      const next = await api.leadReplyFollowUps.saveSettings(settings);
      setSaved(next);
      setSettings(next);
      toast.success("Settings saved");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not save the settings");
    } finally {
      setSavingSettings(false);
    }
  }

  const addDraft = () => setRows((prev) => [{ key: nextKey(), fu: null, seed: newDraft() }, ...prev]);
  const removeRow = (key: string) => setRows((prev) => prev.filter((r) => r.key !== key));
  const onSaved = (key: string, fu: LeadReplyFollowUp) =>
    setRows((prev) => prev.map((r) => (r.key === key ? { ...r, fu } : r)));

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(250px,100%),1fr))] overflow-hidden rounded-2xl border border-border bg-white">
        <div className={CELL}>
          <span className={CELL_TITLE}>How it runs</span>
          <span className="text-[13px] leading-snug text-ink">
            Step 1 waits from the lead&apos;s last message, each next step from the one before. If the lead writes again, it starts over.
          </span>
        </div>
        <div className={CELL}>
          <span className={CELL_TITLE}>24-hour window</span>
          <span className="text-[13px] leading-snug text-ink">
            Under 24 h from their last message: AI, your text or a template. After that: approved template only.
          </span>
        </div>
        <div className={CELL}>
          <span className={CELL_TITLE}>Daily limit per lead</span>
          <div className="flex items-center gap-2">
            <div className="inline-flex items-center rounded-lg border border-border bg-white">
              <button
                type="button"
                aria-label="Lower the daily limit"
                disabled={!canManage || !settings || settings.daily_cap <= 1}
                onClick={() => settings && patchSettings({ daily_cap: settings.daily_cap - 1 })}
                className="flex h-8 w-8 items-center justify-center disabled:opacity-40"
              >
                <Minus size={14} aria-hidden />
              </button>
              <span className="w-7 text-center text-[15px] font-extrabold">{settings?.daily_cap ?? "–"}</span>
              <button
                type="button"
                aria-label="Raise the daily limit"
                disabled={!canManage || !settings || settings.daily_cap >= 10}
                onClick={() => settings && patchSettings({ daily_cap: settings.daily_cap + 1 })}
                className="flex h-8 w-8 items-center justify-center disabled:opacity-40"
              >
                <Plus size={14} aria-hidden />
              </button>
            </div>
            <span className="text-xs text-ink-secondary">a day, across these follow-ups</span>
          </div>
        </div>
        <div className={CELL}>
          <div className="flex items-center justify-between gap-2">
            <span className={CELL_TITLE}>Quiet hours (IST)</span>
            <div className="flex items-center gap-2">
              {dirty && canManage && (
                <button
                  type="button"
                  onClick={saveSettings}
                  disabled={savingSettings}
                  className="h-7 rounded-lg bg-primary px-2.5 text-xs font-bold text-white hover:bg-primary-900 disabled:opacity-60"
                >
                  Save
                </button>
              )}
              <SwitchPill
                size="sm"
                on={settings?.quiet_enabled ?? false}
                disabled={!canManage || !settings}
                onChange={(next) => patchSettings({ quiet_enabled: next })}
                aria-label="Quiet hours on or off"
              />
            </div>
          </div>
          {settings?.quiet_enabled ? (
            <div className="flex items-center gap-1.5">
              <input
                type="time"
                aria-label="Quiet hours start"
                value={settings.quiet_start}
                disabled={!canManage}
                onChange={(e) => patchSettings({ quiet_start: e.target.value })}
                className={TIME_INPUT}
              />
              <span aria-hidden className="text-ink-muted">→</span>
              <input
                type="time"
                aria-label="Quiet hours end"
                value={settings.quiet_end}
                disabled={!canManage}
                onChange={(e) => patchSettings({ quiet_end: e.target.value })}
                className={TIME_INPUT}
              />
            </div>
          ) : (
            <span className="text-[13px] leading-snug text-ink">Off. Messages can go at any time, day or night.</span>
          )}
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 px-0.5 pt-1">
        <h2 className="text-[15px] font-extrabold">
          Follow-ups <span className="font-bold text-ink-muted">· {rows.length} · newest first</span>
        </h2>
        {canManage && (
          <button
            type="button"
            onClick={addDraft}
            className="h-9 rounded-[10px] bg-primary px-3.5 text-[13px] font-bold text-white hover:bg-primary-900"
          >
            + New follow-up
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-ink-muted">No follow-ups yet. Make the first one with &quot;+ New follow-up&quot;.</p>
      ) : (
        rows.map((r) => (
          <LeadReplyCard
            key={r.key}
            fu={r.fu}
            seed={r.seed}
            templates={approved}
            groups={groups}
            canManage={canManage}
            onSaved={(fu) => onSaved(r.key, fu)}
            onRemoved={() => removeRow(r.key)}
          />
        ))
      )}
    </div>
  );
}
