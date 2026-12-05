"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, type CustomerGroup, type LeadReplyFollowUp, type LeadReplySettings, type WabaTemplate } from "@/lib/api";
import { stopFlagsFromParam } from "../inbound-leads/followUpStops";
import type { FormOption } from "./LeadReplyWho";
import FollowUpSettingsStrip from "./FollowUpSettingsStrip";
import LeadReplyCard from "./LeadReplyCard";
import { newDraft, type FollowUpDraft } from "./leadReplyLogic";

interface Row {
  key: string;
  /** null = a new follow-up that has not been saved. */
  fu: LeadReplyFollowUp | null;
  seed: FollowUpDraft;
}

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
  const [forms, setForms] = useState<FormOption[]>([]);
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
    api.leadReplyFollowUps
      .forms()
      .then((res) => setForms(res.data))
      .catch(() => toast.error("Could not load your Instant forms. Reload the page to try again."));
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
      <FollowUpSettingsStrip
        settings={settings}
        saved={saved}
        saving={savingSettings}
        canManage={canManage}
        onChange={patchSettings}
        onSave={saveSettings}
        howItRuns="Step 1 waits from the clock you pick (their last reply, our last message, or whichever came last); each next step waits from the one before. A new message starts it over."
        windowText="Under 24 h from their last message: AI, your text or a template. After that: approved template only."
        capNote="a day, across these follow-ups"
        quietTitle="Quiet hours (IST)"
      />

      <div className="flex items-center justify-between gap-2 px-0.5 pt-1">
        <h2 className="text-sm font-extrabold">
          Follow-ups <span className="font-bold text-ink-muted">· {rows.length} · newest first</span>
        </h2>
        {canManage && (
          <button
            type="button"
            onClick={addDraft}
            className="h-8 rounded-lg bg-primary px-3 text-xs font-bold text-white hover:bg-primary-900"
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
            forms={forms}
            canManage={canManage}
            onSaved={(fu) => onSaved(r.key, fu)}
            onRemoved={() => removeRow(r.key)}
          />
        ))
      )}
    </div>
  );
}
