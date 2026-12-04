"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Store } from "lucide-react";
import { toast } from "sonner";
import { AiraLoader } from "@/components/AiraLoader";
import { ConfirmModal } from "@/components/ConfirmModal";
import { SwitchPill } from "@/components/ui/controls";
import {
  businessLinesApi, DEFAULT_WELCOME, lineError, MAX_BUSINESSES, WELCOME_MAX,
  type BusinessLine, type BusinessLineFields, type BusinessLinesState,
} from "@/lib/businessLinesApi";
import { useSettingsForm } from "../SettingsFormContext";
import { Card, ErrorBox, InShort, PageHeader } from "../payments/MyBusinessUi";
import { BusinessPreview } from "./BusinessPreview";
import { BusinessRow } from "./BusinessRow";

const EMPTY: BusinessLineFields = { name: "", blurb: "", about: "" };
const fieldsOf = (l: BusinessLine): BusinessLineFields => ({ name: l.name, blurb: l.blurb ?? "", about: l.about ?? "" });
const message = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback);

// Settings › My business › Businesses on this number. One WhatsApp number, two to ten businesses.
export default function BusinessesPage() {
  const { canManageSettings } = useSettingsForm();
  const [data, setData] = useState<BusinessLinesState | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [drafts, setDrafts] = useState<Record<string, BusinessLineFields>>({});
  const [rowErrors, setRowErrors] = useState<Record<string, string>>({});
  const [savingId, setSavingId] = useState<string | null>(null);
  const [adding, setAdding] = useState<BusinessLineFields | null>(null);
  const [addError, setAddError] = useState<string | null>(null);
  const [welcome, setWelcome] = useState(DEFAULT_WELCOME);
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [toArchive, setToArchive] = useState<BusinessLine | null>(null);

  const load = useCallback(async () => {
    setState("loading");
    try {
      const d = await businessLinesApi.get();
      setData(d);
      setDrafts(Object.fromEntries(d.lines.filter((l) => l.active).map((l) => [l.id, fieldsOf(l)])));
      setWelcome(d.welcome);
      setState("ready");
    } catch {
      setState("error");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const active = useMemo(() => (data?.lines ?? []).filter((l) => l.active), [data]);
  const atLimit = active.length + (adding ? 1 : 0) >= MAX_BUSINESSES;
  const lineOf = (l: BusinessLine) => drafts[l.id] ?? fieldsOf(l);
  const namesExcept = (id: string | null) => active.filter((l) => l.id !== id).map((l) => lineOf(l).name);

  async function saveSettings(next: { enabled: boolean; welcome: string }) {
    setSettingsBusy(true);
    try {
      const r = await businessLinesApi.saveSettings(next);
      setData((d) => (d ? { ...d, enabled: r.enabled, welcome: r.welcome } : d));
      setWelcome(r.welcome);
      toast.success("Saved");
    } catch (e) {
      toast.error(message(e, "Could not save"));
    } finally {
      setSettingsBusy(false);
    }
  }

  async function saveRow(line: BusinessLine) {
    const d = lineOf(line);
    setSavingId(line.id);
    setRowErrors((r) => ({ ...r, [line.id]: "" }));
    try {
      const saved = await businessLinesApi.update(line.id, { name: d.name.trim(), blurb: d.blurb, about: d.about });
      setData((s) => (s ? { ...s, lines: s.lines.map((x) => (x.id === line.id ? saved : x)) } : s));
      setDrafts((all) => ({ ...all, [line.id]: fieldsOf(saved) }));
      toast.success("Saved");
    } catch (e) {
      setRowErrors((r) => ({ ...r, [line.id]: message(e, "Could not save this business") }));
    } finally {
      setSavingId(null);
    }
  }

  async function saveNew() {
    if (!adding) return;
    setSavingId("new");
    setAddError(null);
    try {
      const saved = await businessLinesApi.add({ ...adding, name: adding.name.trim() });
      // Re-adding an archived name revives that row, so replace by id rather than append.
      setData((s) => (s ? { ...s, lines: [...s.lines.filter((x) => x.id !== saved.id), saved] } : s));
      setDrafts((all) => ({ ...all, [saved.id]: fieldsOf(saved) }));
      setAdding(null);
      toast.success("Added");
    } catch (e) {
      setAddError(message(e, "Could not add this business"));
    } finally {
      setSavingId(null);
    }
  }

  async function archive() {
    const line = toArchive;
    if (!line) return;
    setSavingId(line.id);
    try {
      const saved = await businessLinesApi.archive(line.id);
      setData((s) => (s ? { ...s, lines: s.lines.map((x) => (x.id === line.id ? saved : x)) } : s));
      toast.success(`${line.name} archived`);
    } catch (e) {
      setRowErrors((r) => ({ ...r, [line.id]: message(e, "Could not archive this business") }));
    } finally {
      setSavingId(null);
      setToArchive(null);
    }
  }

  const welcomeDirty = !!data && welcome !== data.welcome;
  const newNameError = adding ? lineError(adding.name, namesExcept(null)) : null;

  return (
    <div className="w-full space-y-4 pb-10 animate-slide-up">
      <PageHeader icon={Store} title="Businesses on this number" subtitle="Run more than one business on this WhatsApp number? New customers tap the one they want, and Anril answers for that business." />
      {state === "loading" ? <AiraLoader inline className="min-h-[200px]" /> : null}
      {state === "error" ? <ErrorBox message="Couldn't load this page." onRetry={() => void load()} /> : null}
      {state === "ready" && data ? (
        <>
          {active.length < 2 ? <InShort>Add at least 2 businesses to turn this on.</InShort> : null}
          {data.enabled ? (
            <InShort>Your Description goes to every customer. Move anything about only one business into that business&apos;s About.</InShort>
          ) : null}
          <Card id="businesses-switch" title="More than one business">
            <div className="flex items-center justify-between gap-3">
              <span className="text-sm font-semibold text-ink">I run more than one business on this number</span>
              <SwitchPill
                on={data.enabled}
                loading={settingsBusy}
                disabled={!canManageSettings || (!data.enabled && active.length < 2)}
                aria-label="I run more than one business on this number"
                onChange={(v) => void saveSettings({ enabled: v, welcome: data.welcome })}
              />
            </div>
          </Card>

          <Card id="businesses-list" title="Your businesses" hint="Each business has its own Save. Customers see the name as a WhatsApp button, so keep it short.">
            <div className="space-y-3">
              {active.map((line) => {
                const d = lineOf(line);
                const saved = fieldsOf(line);
                const dirty = d.name.trim() !== saved.name || d.blurb !== saved.blurb || d.about !== saved.about;
                const nameError = lineError(d.name, namesExcept(line.id));
                return (
                  <BusinessRow
                    key={line.id}
                    idPrefix={`line-${line.id}`}
                    value={d}
                    onChange={(next) => setDrafts((all) => ({ ...all, [line.id]: next }))}
                    nameError={nameError}
                    serverError={rowErrors[line.id] || null}
                    canManage={canManageSettings}
                    canSave={dirty && !nameError}
                    saving={savingId === line.id}
                    saveLabel="Save"
                    onSave={() => void saveRow(line)}
                    otherLabel="Archive"
                    onOther={() => setToArchive(line)}
                  />
                );
              })}
              {adding ? (
                <BusinessRow
                  idPrefix="line-new"
                  value={adding}
                  onChange={setAdding}
                  nameError={adding.name ? newNameError : null}
                  serverError={addError}
                  canManage={canManageSettings}
                  canSave={!newNameError}
                  saving={savingId === "new"}
                  saveLabel="Add"
                  onSave={() => void saveNew()}
                  otherLabel="Cancel"
                  onOther={() => { setAdding(null); setAddError(null); }}
                />
              ) : null}
              {canManageSettings && !adding ? (
                <button
                  type="button"
                  disabled={atLimit}
                  onClick={() => { setAdding({ ...EMPTY }); setAddError(null); }}
                  className="min-h-11 rounded-xl border border-border px-4 text-sm font-semibold text-ink disabled:opacity-50"
                >
                  + Add business
                </button>
              ) : null}
              {atLimit && !adding ? <p className="text-sm text-ink-muted">You have {MAX_BUSINESSES} businesses, the most one number can have.</p> : null}
            </div>
          </Card>
          <Card id="businesses-welcome" title="Welcome line" hint="The first thing a new customer reads, above the choices.">
            <label htmlFor="businesses-welcome-input" className="sr-only">Welcome line</label>
            <input
              id="businesses-welcome-input"
              value={welcome}
              maxLength={WELCOME_MAX}
              disabled={!canManageSettings}
              onChange={(e) => setWelcome(e.target.value)}
              className="min-h-11 w-full rounded-xl border border-border bg-white px-3 text-sm text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:bg-surface-subtle disabled:text-ink-muted"
            />
            {canManageSettings ? (
              <button
                type="button"
                disabled={!welcomeDirty || settingsBusy}
                onClick={() => void saveSettings({ enabled: data.enabled, welcome })}
                className="mt-3 min-h-11 rounded-xl bg-primary px-4 text-sm font-semibold text-white disabled:opacity-50"
              >
                {settingsBusy ? <Loader2 size={16} className="inline animate-spin" aria-hidden="true" /> : null} Save welcome line
              </button>
            ) : null}
          </Card>
          <Card id="businesses-preview" title="What a new customer sees" hint="A picture only: nothing is sent.">
            <BusinessPreview welcome={welcome} lines={active.map((l) => ({ name: lineOf(l).name, blurb: lineOf(l).blurb }))} />
          </Card>
          {!canManageSettings && <p className="font-body text-xs text-ink-muted">Only people who can change settings can edit this.</p>}
        </>
      ) : null}
      <ConfirmModal
        open={!!toArchive}
        onClose={() => setToArchive(null)}
        onConfirm={() => void archive()}
        title="Archive this business?"
        description={`Archive ${toArchive?.name ?? ""}? Customers won't see it in the welcome any more. Its files keep their label, so adding it back brings them back.`}
        tone="warning"
        confirmLabel="Archive"
        loading={!!toArchive && savingId === toArchive.id}
      />
    </div>
  );
}
