"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Inbox, MessagesSquare, Moon, Send, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { SetupShell } from "@/components/ai-setup/SetupShell";
import { api, type AutoReplySource } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useSettingsForm } from "../SettingsFormContext";
import { CONNECT_CHANNELS_HREF, countOffRows, switchState, type Field, type Flags } from "./connected";
import { HandoverFields, useInboxConfig, type InboxConfigState } from "../InboxConfigPanel";
import { AfterHoursFields, useAfterHours } from "../AfterHoursPanel";
import {
  Fact,
  Facts,
  SaveButton,
  SaveStatus,
  SectionFooter,
  SectionLoadGate,
  SettingsAccordion,
  SettingsSection,
  SummaryHint,
  SwitchPill,
  type SaveState,
  type SectionLoadState,
} from "../SettingsSection";

// Backend: services/automation_guards.py. A missing value means ON, so a source added later starts on.
const AI_KEY = "ai_auto_reply_enabled";
const TEMPLATE_KEY = "instant_templates_enabled";
const SOURCES_KEY = "auto_reply_sources";
const SECTION_ID = "automations_ai";

const GROUP_LABELS: Record<AutoReplySource["group"], string> = {
  channel: "Chat channels",
  lead: "Lead sources",
};

/** Where each lead source's welcome template is picked. */
const TEMPLATE_HOME: Record<string, { href: string; where: string }> = {
  instant_forms: { href: "/dashboard/meta-ads/instant-forms", where: "each form" },
  indiamart: { href: "/dashboard/settings/connect-channels", where: "IndiaMART tile" },
  justdial: { href: "/dashboard/settings/connect-channels", where: "JustDial tile" },
  website: { href: "/dashboard/auto-messages", where: "Website form" },
  partner: { href: "/dashboard/developer", where: "Developer" },
};

function parseFlags(raw: string | undefined): Flags {
  if (!raw || raw === "Not set") return {};
  try {
    const data = JSON.parse(raw);
    return data && typeof data === "object" && !Array.isArray(data) ? (data as Flags) : {};
  } catch {
    return {};
  }
}

/** Only the switches that are off are kept: missing = on. */
function prune(flags: Flags): Flags {
  const out: Flags = {};
  for (const [key, row] of Object.entries(flags)) {
    const off = Object.fromEntries(Object.entries(row).filter(([, v]) => v === false));
    if (Object.keys(off).length) out[key] = off;
  }
  return out;
}

function sameFlags(a: Flags, b: Flags): boolean {
  const norm = (f: Flags) =>
    JSON.stringify(Object.entries(prune(f)).map(([k, v]) => [k, Object.keys(v).sort()]).sort());
  return norm(a) === norm(b);
}

export default function RepliesAndHandoverPage() {
  const { settingFor, drafts, setDrafts, saveStates, canManageSettings, handleSave } = useSettingsForm();
  const [sources, setSources] = useState<AutoReplySource[]>([]);
  const [loadState, setLoadState] = useState<SectionLoadState>("loading");

  const load = useCallback(async () => {
    setLoadState("loading");
    try {
      const res = await api.settings.getAutoReplySources();
      setSources(res.sources);
      setLoadState("ready");
    } catch {
      setLoadState("error");
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  // What was just saved, shown until the save's reload finishes. handleSave clears the drafts
  // before it reloads the settings, so without this the switches flash back to the old values.
  const [saving, setSaving] = useState<{ ai: boolean; templates: boolean; flags: Flags } | null>(null);

  const storedMaster = (key: string) => settingFor(key)?.display_value !== "false";
  // An empty draft is the form's copy of a never-set value: treat it as not edited (default on).
  const master = (key: string) => (drafts[key] ? drafts[key] === "true" : storedMaster(key));
  const aiOn = saving?.ai ?? master(AI_KEY);
  const templatesOn = saving?.templates ?? master(TEMPLATE_KEY);

  const storedFlags = useMemo(() => parseFlags(settingFor(SOURCES_KEY)?.display_value), [settingFor]);
  const flags = saving?.flags ?? (drafts[SOURCES_KEY] ? parseFlags(drafts[SOURCES_KEY]) : storedFlags);

  const save = async () => {
    setSaving({ ai: aiOn, templates: templatesOn, flags });
    try {
      await handleSave(SECTION_ID, [AI_KEY, TEMPLATE_KEY, SOURCES_KEY]);
    } finally {
      setSaving(null);
    }
  };

  const dirty =
    aiOn !== storedMaster(AI_KEY) || templatesOn !== storedMaster(TEMPLATE_KEY) || !sameFlags(flags, storedFlags);

  const setMaster = (key: string, next: boolean) => setDrafts((d) => ({ ...d, [key]: next ? "true" : "false" }));
  const setRow = (key: string, field: Field, next: boolean) => {
    const updated = prune({ ...flags, [key]: { ...flags[key], [field]: next } });
    setDrafts((d) => ({ ...d, [SOURCES_KEY]: JSON.stringify(updated) }));
  };

  const offRows = countOffRows(sources, flags);
  const status =
    !aiOn && !templatesOn
      ? { label: "Off", tone: "off" as const }
      : aiOn && templatesOn && offRows === 0
        ? { label: "On", tone: "on" as const }
        : { label: "Partly on", tone: "warn" as const };

  const groups = (["channel", "lead"] as const)
    .map((g) => ({ group: g, rows: sources.filter((s) => s.group === g) }))
    .filter((g) => g.rows.length > 0);

  const cell = (source: AutoReplySource, field: Field, masterOn: boolean) => {
    if (!source[field]) {
      return (
        <span className="font-body text-xs text-ink-muted" aria-label="Not available">
          –
        </span>
      );
    }
    const { on, disabled } = switchState(flags, source, field, masterOn, !canManageSettings || saving !== null);
    return (
      <SwitchPill
        on={on}
        size="sm"
        disabled={disabled}
        aria-label={`${source.label} ${field === "ai" ? "AI replies" : "instant template"}`}
        onChange={(next) => setRow(source.key, field, next)}
      />
    );
  };

  return (
    <SetupShell>
    <SettingsAccordion>
      <SettingsSection
        id="ai-auto-reply"
        icon={Sparkles}
        accent="violet"
        title="Auto-Reply"
        description="Control which messages are sent automatically: AI responses in conversations and welcome templates for new leads. Messages sent by your team are not affected."
        status={status}
        dirty={dirty}
        summary={
          status.tone === "off" ? (
            <SummaryHint>Paused. No automatic messages are sent; incoming messages are held for your team.</SummaryHint>
          ) : (
            <Facts>
              <Fact icon={MessagesSquare}>AI replies {aiOn ? "on" : "off"}</Fact>
              <Fact icon={Send}>Instant templates {templatesOn ? "on" : "off"}</Fact>
              {offRows > 0 && <Fact>{offRows} source{offRows === 1 ? "" : "s"} switched off</Fact>}
            </Facts>
          )
        }
      >
        <SectionLoadGate state={loadState} onRetry={load}>
          <div className="grid gap-3 sm:grid-cols-2">
            <MasterCard
              icon={MessagesSquare}
              title="AI Replies"
              on={aiOn}
              disabled={!canManageSettings || saving !== null}
              onChange={(next) => setMaster(AI_KEY, next)}
              offText="AI responses are paused on all channels, including media acknowledgements, typing indicators, follow-ups and reminders. Incoming messages are held for your team."
              onText="AI responds to incoming messages on the channels and lead sources enabled below."
            />
            <MasterCard
              icon={Send}
              title="Instant Templates"
              on={templatesOn}
              disabled={!canManageSettings || saving !== null}
              onChange={(next) => setMaster(TEMPLATE_KEY, next)}
              offText="Welcome templates are paused for all lead sources. New leads are still created and assigned."
              onText="New leads receive a welcome template from the lead sources enabled below."
            />
          </div>

          <div className="mt-4 overflow-x-auto">
            <table className="w-full border-collapse font-body text-sm">
              <thead>
                <tr className="border-b border-border-subtle">
                  <th className="py-2 pr-2 text-left font-label text-[10.5px] font-bold uppercase tracking-wider text-ink-muted">Source</th>
                  <th className="w-20 py-2 text-center font-label leading-tight sm:w-36 text-[10.5px] font-bold uppercase tracking-wider text-ink-muted">Instant template</th>
                  <th className="w-20 py-2 text-center font-label leading-tight sm:w-36 text-[10.5px] font-bold uppercase tracking-wider text-ink-muted">AI replies</th>
                </tr>
              </thead>
              {groups.map(({ group, rows }) => (
                <tbody key={group}>
                  <tr>
                    <td colSpan={3} className="bg-surface-subtle px-2 py-1.5 font-label text-[10.5px] font-bold uppercase tracking-wider text-ink-muted">
                      {GROUP_LABELS[group]}
                    </td>
                  </tr>
                  {rows.map((s) => (
                    <tr key={s.key} className="border-b border-border-subtle last:border-b-0">
                      <td className="py-2.5 pr-2">
                        <span className="font-medium text-ink">{s.label}</span>
                        {s.connected ? (
                          s.hint && <span className="block text-xs text-ink-muted">{s.hint}</span>
                        ) : (
                          <span className="block text-xs text-ink-muted">
                            Not connected ·{" "}
                            <Link href={CONNECT_CHANNELS_HREF} className="font-semibold text-primary hover:underline">
                              Connect
                            </Link>
                          </span>
                        )}
                        {s.template && TEMPLATE_HOME[s.key] && (
                          <Link href={TEMPLATE_HOME[s.key].href} className="block font-body text-xs font-semibold text-primary hover:underline">
                            Template: set in {TEMPLATE_HOME[s.key].where} · change
                          </Link>
                        )}
                      </td>
                      <td className="py-2.5 text-center">
                        <div className="flex justify-center">{cell(s, "template", templatesOn)}</div>
                      </td>
                      <td className="py-2.5 text-center">
                        <div className="flex justify-center">{cell(s, "ai", aiOn)}</div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              ))}
            </table>
          </div>

          <p className="mt-3 font-body text-xs leading-relaxed text-ink-muted">
            An automatic message is sent only when both its master setting above and its source are enabled. AI
            response settings for a lead source also apply to that lead&apos;s later conversations; for example, an
            IndiaMART lead messaging on WhatsApp requires both WhatsApp and IndiaMART to be enabled. Messages sent by
            your team, broadcasts, scheduled templates, opt-out confirmations and payment notifications are always
            delivered.
          </p>

          <SectionFooter
            status={<SaveStatus state={saveStates[SECTION_ID] ?? "idle"} dirty={dirty} idleLabel={`Auto-Reply is ${status.label.toLowerCase()}`} />}
          >
            <SaveButton
              state={saveStates[SECTION_ID] ?? "idle"}
              dirty={dirty}
              disabled={!canManageSettings}
              onClick={save}
            />
          </SectionFooter>
        </SectionLoadGate>
      </SettingsSection>

      <HandoverSection canManage={canManageSettings} />
      <ClosedSection canManage={canManageSettings} />
    </SettingsAccordion>
    </SetupShell>
  );
}

/** Save one block on its own (the handover and after-hours hooks return an error message, or null). */
function useBlockSave(save: () => Promise<string | null>, okText: string) {
  const [state, setState] = useState<SaveState>("idle");
  const run = async () => {
    setState("saving");
    const err = await save();
    if (err) {
      setState("idle");
      toast.error(err);
      return;
    }
    setState("saved");
    toast.success(okText);
    setTimeout(() => setState("idle"), 2000);
  };
  return { state, run };
}

/** Inbox & handover: when the AI hands a chat to your team, who gets it (round robin or a person), on which channels. */
function HandoverSection({ canManage }: { canManage: boolean }) {
  const inbox: InboxConfigState = useInboxConfig();
  const { state, run } = useBlockSave(inbox.save, "Inbox & handover saved");
  const ready = inbox.loadState === "ready";
  const locked = !canManage || state === "saving";
  return (
    <SettingsSection
      id="inbox-handover"
      icon={Inbox}
      accent="violet"
      title="Inbox & handover"
      description="When the AI stops and passes the chat to your team for follow-up."
      status={ready ? { label: inbox.draft.enabled ? "Enabled" : "Disabled", tone: inbox.draft.enabled ? "on" : "off" } : undefined}
      dirty={inbox.dirty}
      headerAction={
        ready ? (
          <SwitchPill
            on={inbox.draft.enabled}
            size="sm"
            disabled={locked}
            aria-label="Inbox & handover on or off"
            onChange={(v) => inbox.setDraft({ ...inbox.draft, enabled: v })}
          />
        ) : undefined
      }
    >
      <SectionLoadGate state={inbox.loadState} onRetry={inbox.load}>
        {!inbox.draft.enabled && (
          <p className="mb-4 rounded-xl border border-border-subtle bg-surface-subtle px-3 py-2 font-body text-xs text-ink-muted">
            Off, so no handovers are created automatically. Turn it on with the switch above, then Save.
          </p>
        )}
        <HandoverFields state={inbox} disabled={locked} />
        <SectionFooter status={<SaveStatus state={state} dirty={inbox.dirty} idleLabel={inbox.draft.enabled ? "Handover is live" : "Handover is off"} />}>
          <SaveButton state={state} dirty={inbox.dirty} disabled={!canManage} onClick={run} />
        </SectionFooter>
      </SectionLoadGate>
    </SettingsSection>
  );
}

/** What Anril says while the team is out (open hours, or the times set here). */
function ClosedSection({ canManage }: { canManage: boolean }) {
  const afterHours = useAfterHours();
  const { state, run } = useBlockSave(afterHours.save, "Closed-hours message saved");
  const ready = afterHours.loadState === "ready";
  const locked = !canManage || state === "saving";
  return (
    <SettingsSection
      id="when-closed"
      icon={Moon}
      accent="violet"
      title="When you're closed"
      description="What Anril says while the team is out."
      status={ready ? { label: afterHours.draft.enabled ? "On" : "Off", tone: afterHours.draft.enabled ? "on" : "off" } : undefined}
      dirty={afterHours.dirty}
      headerAction={
        ready ? (
          <SwitchPill
            on={afterHours.draft.enabled}
            size="sm"
            disabled={locked}
            aria-label="Closed-hours message on or off"
            onChange={(v) => afterHours.setDraft({ ...afterHours.draft, enabled: v })}
          />
        ) : undefined
      }
    >
      <SectionLoadGate state={afterHours.loadState} onRetry={afterHours.load}>
        <AfterHoursFields state={afterHours} disabled={locked} />
        <SectionFooter status={<SaveStatus state={state} dirty={afterHours.dirty} idleLabel={afterHours.draft.enabled ? "Closed-hours message is on" : "Closed-hours message is off"} />}>
          <SaveButton state={state} dirty={afterHours.dirty} disabled={!canManage} onClick={run} />
        </SectionFooter>
      </SectionLoadGate>
    </SettingsSection>
  );
}

function MasterCard({
  icon: Icon,
  title,
  on,
  disabled,
  onChange,
  onText,
  offText,
}: {
  icon: typeof Sparkles;
  title: string;
  on: boolean;
  disabled: boolean;
  onChange: (next: boolean) => void;
  onText: string;
  offText: string;
}) {
  return (
    <div
      className={cn(
        "flex items-start gap-3 rounded-xl border p-3.5 transition-colors",
        on ? "border-primary/20 bg-primary/[0.03]" : "border-border bg-surface-subtle",
      )}
    >
      <Icon size={16} className={cn("mt-0.5 shrink-0", on ? "text-primary" : "text-ink-muted")} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 font-body text-sm font-semibold text-ink">
          {title}
          <span
            className={cn(
              "rounded-full px-2 py-px font-label text-[10px] font-bold tracking-wide",
              on ? "bg-emerald-50 text-emerald-700" : "bg-white text-ink-muted ring-1 ring-border",
            )}
          >
            {on ? "ON" : "OFF"}
          </span>
        </div>
        <p className="mt-0.5 font-body text-xs leading-relaxed text-ink-muted">{on ? onText : offText}</p>
      </div>
      <SwitchPill on={on} size="sm" disabled={disabled} aria-label={`${title} on or off`} onChange={onChange} />
    </div>
  );
}
