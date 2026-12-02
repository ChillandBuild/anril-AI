"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, type CampaignBroadcastOption, type CampaignFollowUp, type CustomerGroup, type LeadReplySettings, type WabaTemplate } from "@/lib/api";
import type { FormOption } from "./LeadReplyWho";
import FollowUpSettingsStrip from "./FollowUpSettingsStrip";
import CampaignCard from "./CampaignCard";
import { newCampaignDraft, type CampaignDraft } from "./campaignLogic";

interface Row {
  key: string;
  /** null = a new follow-up that has not been saved. */
  fu: CampaignFollowUp | null;
  seed: CampaignDraft;
}

export default function CampaignFollowUps({
  templates,
  canManage,
}: {
  templates: WabaTemplate[];
  canManage: boolean;
}) {
  const approved = templates.filter((t) => t.status === "APPROVED");
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [groups, setGroups] = useState<CustomerGroup[]>([]);
  const [forms, setForms] = useState<FormOption[]>([]);
  const [broadcasts, setBroadcasts] = useState<CampaignBroadcastOption[]>([]);
  const [saved, setSaved] = useState<LeadReplySettings | null>(null);
  const [settings, setSettings] = useState<LeadReplySettings | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);
  const counter = useRef(0);
  const nextKey = () => `row-${counter.current++}`;

  useEffect(() => {
    api.campaignFollowUps
      .list()
      .then((res) => {
        setRows(res.data.map((fu) => ({ key: fu.id, fu, seed: newCampaignDraft() })));
        setSaved(res.settings);
        setSettings(res.settings);
      })
      .catch((err) => toast.error(err instanceof Error ? err.message : "Could not load the follow-ups"))
      .finally(() => setLoading(false));
    api.customerGroups
      .list()
      .then(setGroups)
      .catch(() => {});
    api.campaignFollowUps
      .broadcasts()
      .then((res) => setBroadcasts(res.data))
      .catch(() => {});
    api.leadReplyFollowUps
      .forms()
      .then((res) => setForms(res.data))
      .catch(() => {});
  }, []);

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

  const addDraft = () => setRows((prev) => [{ key: nextKey(), fu: null, seed: newCampaignDraft() }, ...prev]);
  const removeRow = (key: string) => setRows((prev) => prev.filter((r) => r.key !== key));
  const onSaved = (key: string, fu: CampaignFollowUp) =>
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
        howItRuns="Each follow-up picks a broadcast. Step 1 waits from the clock you pick (their last reply, our last message, or whichever came last); each next step waits from the one before."
        windowText="AI or your text reach only people who wrote in the last 24 h; the rest get the backup template. After 24 h: template only."
        capNote="a day, shared with Lead Reply follow-ups"
        quietTitle="Quiet hours (IST) · shared"
      />

      <div className="flex items-center justify-between gap-2 px-0.5 pt-1">
        <h2 className="text-sm font-extrabold">
          Campaign follow-ups <span className="font-bold text-ink-muted">· {rows.length} · newest first</span>
        </h2>
        {canManage && (
          <button
            type="button"
            onClick={addDraft}
            className="h-8 shrink-0 whitespace-nowrap rounded-lg bg-primary px-3 text-xs font-bold text-white hover:bg-primary-900"
          >
            + New follow-up
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-ink-muted">No campaign follow-ups yet. Make the first one with &quot;+ New follow-up&quot;.</p>
      ) : (
        rows.map((r) => (
          <CampaignCard
            key={r.key}
            fu={r.fu}
            seed={r.seed}
            templates={approved}
            groups={groups}
            forms={forms}
            broadcasts={broadcasts}
            canManage={canManage}
            onSaved={(fu) => onSaved(r.key, fu)}
            onRemoved={() => removeRow(r.key)}
          />
        ))
      )}
    </div>
  );
}
