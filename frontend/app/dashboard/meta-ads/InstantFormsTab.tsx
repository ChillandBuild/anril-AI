"use client";

import { useState } from "react";
import type { ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ClipboardList, Info, Link2, RefreshCw, ShieldAlert, type LucideIcon } from "lucide-react";
import { toast } from "sonner";
import { useAuthRole } from "@/app/dashboard/contexts/AuthRoleContext";
import { useInstantFormsOverview, useInstantFormsStatus } from "@/hooks/useApi";
import { api } from "@/lib/api";
import type { InstantFormHelloStatus, InstantFormRange, InstantFormSummary } from "@/lib/api";
import { Pagination, usePagedList } from "@/components/ui/Pagination";
import { cn } from "@/lib/utils";
import { HoverTip } from "./HoverTip";
import { LeadsDownloadButton } from "./LeadsDownloadButton";
import { MobileRecordCard, MobileRecordHeader } from "@/components/MobileRecord";
import { DatesMenu, TOOLBAR_BUTTON } from "./reportControls";
import { formTemplateText, helloLook } from "./instantFormsDelivery";
import {
  FormStatusBadge,
  InstantFormStatCards,
  LoadErrorCard,
  StatCardsSkeleton,
  countText,
  dateTimeText,
  errorMessage,
  inrText,
  localDate,
} from "./instantFormsShared";

const PRIMARY_BUTTON =
  "inline-flex h-9 items-center justify-center gap-1.5 rounded-xl bg-primary px-4 font-label text-xs font-bold text-white shadow-sm transition-colors hover:bg-primary/90 disabled:opacity-40";

const COLUMNS: { label: string; right?: boolean }[] = [
  { label: "Form" },
  { label: "Leads", right: true },
  { label: "Cost per lead", right: true },
  { label: "WhatsApp template" },
  { label: "Sent", right: true },
  { label: "Replied", right: true },
  { label: "Last lead" },
];

/** The centred card for each setup step (connect, permission, turn on). */
function SetupCard({
  icon: Icon,
  title,
  children,
  footer,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
  footer: ReactNode;
}) {
  return (
    <section className="flex flex-col items-center rounded-2xl border border-[#e2e8f0] bg-white px-6 py-14 text-center shadow-sm">
      <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-primary-50">
        <Icon size={24} className="text-primary-500" aria-hidden="true" />
      </div>
      <h2 className="mb-1 text-base font-bold text-[#1e293b]">{title}</h2>
      <div className="mb-5 max-w-md font-body text-sm leading-relaxed text-[#94a3b8]">{children}</div>
      {footer}
    </section>
  );
}

/** The small on/off switch for a form's ready-made hello. It never opens the form row. */
function HelloSwitch({ on, busy, onChange }: { on: boolean; busy: boolean; onChange: (next: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={on ? "Turn the ready-made hello off for this form" : "Turn the ready-made hello on for this form"}
      title={on ? "Turn the ready-made hello off for this form" : "Turn the ready-made hello on for this form"}
      disabled={busy}
      onClick={(event) => {
        event.stopPropagation();
        onChange(!on);
      }}
      onKeyDown={(event) => event.stopPropagation()}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-300 disabled:opacity-40",
        on ? "bg-primary" : "bg-[#cbd5e1]",
      )}
    >
      <span
        className={cn(
          "inline-block h-4 w-4 rounded-full bg-white shadow transition-transform",
          on ? "translate-x-[18px]" : "translate-x-0.5",
        )}
      />
    </button>
  );
}

function TemplateCell({
  form,
  hello,
  canManage,
  busy,
  onToggle,
}: {
  form: InstantFormSummary;
  hello: InstantFormHelloStatus | undefined;
  canManage: boolean;
  busy: boolean;
  onToggle: (next: boolean) => void;
}) {
  const look = formTemplateText(form, hello);
  if (look.kind === "own") {
    return <span className="block truncate font-label font-semibold text-[#0A1528]" title={look.text}>{look.text}</span>;
  }
  const on = form.auto_hello !== false;
  const badge =
    look.kind === "auto" ? (
      <span
        className="inline-flex rounded-full bg-emerald-50 px-2 py-0.5 font-label text-xs font-bold text-emerald-700"
        title="New leads of this form get the ready-made hello"
      >
        auto
      </span>
    ) : look.kind === "auto_waiting" ? (
      <span className="inline-flex rounded-full bg-blue-50 px-2 py-0.5 font-label text-xs font-bold text-blue-800">{look.text}</span>
    ) : look.kind === "off" ? (
      <span className="inline-flex rounded-full bg-[#f1f5f9] px-2 py-0.5 font-label text-xs font-bold text-[#475569]">Off</span>
    ) : (
      <span className="inline-flex rounded-full bg-amber-50 px-2 py-0.5 font-label text-xs font-bold text-amber-800">Not set</span>
    );
  return (
    <span className="flex items-center gap-2">
      {badge}
      {canManage && <HelloSwitch on={on} busy={busy} onChange={onToggle} />}
    </span>
  );
}

function FormRow({
  form,
  hello,
  canManage,
  busy,
  onToggleHello,
  onOpen,
}: {
  form: InstantFormSummary;
  hello: InstantFormHelloStatus | undefined;
  canManage: boolean;
  busy: boolean;
  onToggleHello: (next: boolean) => void;
  onOpen: () => void;
}) {
  return (
    <tr
      tabIndex={0}
      title="Open this form"
      onClick={onOpen}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen();
      }}
      className="group cursor-pointer transition-colors hover:bg-[#f8fafc] focus:bg-[#f8fafc] focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary-200"
    >
      <td className="min-w-[240px] max-w-[320px] px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="min-w-0 truncate font-label text-[13px] font-bold text-[#0A1528] group-hover:text-primary-700" title={form.name}>
            {form.name}
          </span>
          <FormStatusBadge status={form.status} />
        </div>
        {form.ad_names && form.ad_names.length > 0 && (
          <div className="mt-0.5 truncate font-body text-[11px] text-[#475569]" title={form.ad_names.join(", ")}>
            {form.ad_names.length === 1 ? "Ad" : "Ads"}: <span className="font-semibold text-[#0A1528]">{form.ad_names.join(", ")}</span>
          </div>
        )}
        {!form.ad_names?.length && form.past_ad_names && form.past_ad_names.length > 0 && (
          <div
            className="mt-0.5 truncate font-body text-[11px] text-[#475569]"
            title={`No ad uses this form now. Its leads came from: ${form.past_ad_names.join(", ")}`}
          >
            {form.past_ad_names.length === 1 ? "Ad" : "Ads"} (before):{" "}
            <span className="font-semibold text-[#0A1528]">{form.past_ad_names.join(", ")}</span>
          </div>
        )}
        <div className="mt-0.5 font-body text-[11px] text-[#94a3b8]">
          {form.questions} {form.questions === 1 ? "question" : "questions"}
        </div>
      </td>
      <td className="whitespace-nowrap px-4 py-3 text-right text-xs font-semibold tabular-nums text-on-surface">
        {countText(form.leads)}
        <LeadsDownloadButton
          label="Download every lead on this form"
          download={() => api.instantForms.downloadFormLeads(form.form_id, form.name)}
        />
      </td>
      <td className="whitespace-nowrap px-4 py-3 text-right text-xs tabular-nums">{inrText(form.cost_per_lead)}</td>
      <td className="max-w-[260px] px-4 py-3 text-xs">
        <TemplateCell form={form} hello={hello} canManage={canManage} busy={busy} onToggle={onToggleHello} />
      </td>
      <td className="whitespace-nowrap px-4 py-3 text-right text-xs tabular-nums">{countText(form.template_sent)}</td>
      <td className="whitespace-nowrap px-4 py-3 text-right text-xs tabular-nums">{countText(form.replied)}</td>
      <td className="whitespace-nowrap px-4 py-3 text-xs text-on-surface-muted">{dateTimeText(form.last_lead_at)}</td>
    </tr>
  );
}

function FormCard({
  form,
  hello,
  canManage,
  busy,
  onToggleHello,
  onOpen,
}: {
  form: InstantFormSummary;
  hello: InstantFormHelloStatus | undefined;
  canManage: boolean;
  busy: boolean;
  onToggleHello: (next: boolean) => void;
  onOpen: () => void;
}) {
  const ads = form.ad_names?.length ? form.ad_names : form.past_ad_names;
  const adsText = ads && ads.length > 0 ? `${ads.length === 1 ? "Ad" : "Ads"}${form.ad_names?.length ? "" : " (before)"}: ${ads.join(", ")}` : null;
  return (
    <MobileRecordCard onClick={onOpen} className="cursor-pointer p-3">
      <MobileRecordHeader
        title={form.name}
        subtitle={adsText ?? `${form.questions} ${form.questions === 1 ? "question" : "questions"}`}
        aside={<FormStatusBadge status={form.status} />}
      />
      <div className="mt-2 flex flex-wrap items-center gap-x-1 text-[13px] text-on-surface">
        <span className="font-semibold tabular-nums">{countText(form.leads)} {form.leads === 1 ? "lead" : "leads"}</span>
        <LeadsDownloadButton
          label="Download every lead on this form"
          download={() => api.instantForms.downloadFormLeads(form.form_id, form.name)}
        />
        <span className="text-on-surface-muted">· Cost per lead {inrText(form.cost_per_lead)} · Sent {countText(form.template_sent)} · Replied {countText(form.replied)}</span>
      </div>
      <div className="mt-2 flex items-center justify-between gap-2 text-xs">
        <span className="text-on-surface-muted">Last lead {dateTimeText(form.last_lead_at)}</span>
        <div className="min-w-0" onClick={(event) => event.stopPropagation()}>
          <TemplateCell form={form} hello={hello} canManage={canManage} busy={busy} onToggle={onToggleHello} />
        </div>
      </div>
    </MobileRecordCard>
  );
}

export function InstantFormsTab() {
  const router = useRouter();
  const { role, permissions } = useAuthRole();
  const canManage = role === "owner" || permissions.includes("meta_ads.manage");
  const [dateFrom, setDateFrom] = useState(() => localDate(29));
  const [dateTo, setDateTo] = useState(() => localDate());
  const [turningOn, setTurningOn] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [settingUpHello, setSettingUpHello] = useState(false);
  const [helloBusy, setHelloBusy] = useState<string | null>(null);

  const { data: status, error: statusError, mutate: mutateStatus } = useInstantFormsStatus();
  const showOverview = status?.state === "ready" && status.subscribed && status.forms > 0;
  const range: InstantFormRange = { date_from: dateFrom, date_to: dateTo };
  const { data: overview, error: overviewError, mutate: mutateOverview } = useInstantFormsOverview(
    showOverview ? range : null,
  );

  const formPages = usePagedList(overview?.forms ?? [], `${dateFrom}|${dateTo}`);

  async function handleTurnOn() {
    setTurningOn(true);
    try {
      const result = await api.instantForms.connect();
      toast.success(`Found ${result.forms} form(s). Importing past leads — this can take a minute.`);
      await Promise.all([mutateStatus(), mutateOverview()]);
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setTurningOn(false);
    }
  }

  async function handleSync() {
    setSyncing(true);
    try {
      const result = await api.instantForms.sync();
      toast.success(`Synced. ${result.forms} form(s) checked.`);
      await mutateOverview();
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setSyncing(false);
    }
  }

  async function handleSetupHello() {
    setSettingUpHello(true);
    try {
      await api.instantForms.setupHello();
      toast.success("Sent to WhatsApp for approval. This usually takes a few minutes.");
      await mutateOverview();
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setSettingUpHello(false);
    }
  }

  async function handleToggleHello(formId: string, next: boolean) {
    setHelloBusy(formId);
    try {
      await api.instantForms.setAutoHello(formId, next);
      await mutateOverview();
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setHelloBusy(null);
    }
  }

  function openForm(formId: string) {
    router.push(`/dashboard/meta-ads/instant-forms/${encodeURIComponent(formId)}`);
  }

  function renderSetup() {
    if (!status) {
      return statusError ? (
        <LoadErrorCard title="Could not load instant forms" message={errorMessage(statusError)} onRetry={() => mutateStatus()} />
      ) : (
        <div className="space-y-[18px]" aria-hidden="true">
          <div className="h-10 w-64 animate-pulse rounded-xl bg-stone-200/70" />
          <StatCardsSkeleton />
        </div>
      );
    }
    if (status.state === "no_page") {
      return (
        <SetupCard
          icon={Link2}
          title="Connect your Facebook Page"
          footer={
            <Link href="/dashboard/settings/connect-channels" className={PRIMARY_BUTTON}>
              Connect Page
            </Link>
          }
        >
          Instant form leads come from the Facebook Page your ads run from. Connect it first.
        </SetupCard>
      );
    }
    if (status.state === "needs_permission" || status.state === "needs_reconnect") {
      return (
        <SetupCard
          icon={ShieldAlert}
          title="Allow Anril to read your form leads"
          footer={
            <>
              <Link href="/dashboard/settings/connect-channels" className={PRIMARY_BUTTON}>
                Reconnect Facebook
              </Link>
              {status.message && (
                <p className="mt-3 max-w-md font-body text-[11px] text-[#94a3b8]">Meta says: {status.message}</p>
              )}
            </>
          }
        >
          Reconnect Facebook and tick every permission Meta asks for, including access to leads. Your Page admin can do this in a minute.
        </SetupCard>
      );
    }
    if (status.state === "error") {
      return (
        <LoadErrorCard
          title="Instant forms are not available right now"
          message={status.message ?? "Something went wrong. Try again in a moment."}
          onRetry={() => mutateStatus()}
        />
      );
    }
    if (!status.subscribed || status.forms === 0) {
      return (
        <SetupCard
          icon={ClipboardList}
          title="Turn on Instant form leads"
          footer={
            canManage ? (
              <button type="button" onClick={handleTurnOn} disabled={turningOn} className={PRIMARY_BUTTON}>
                {turningOn ? "Turning on…" : "Turn on"}
              </button>
            ) : (
              <p className="font-label text-xs font-bold text-[#475569]">Ask an admin to turn this on</p>
            )
          }
        >
          Anril will receive every new form lead the moment it&apos;s submitted, send your WhatsApp template, and import the last 90 days of leads to view here.
        </SetupCard>
      );
    }
    return renderMain();
  }

  function renderMain() {
    const hello = overview?.hello_template ? helloLook(overview.hello_template.status) : null;
    return (
      <div className="space-y-[18px]">
        <div className="flex flex-wrap items-center gap-2">
          <DatesMenu
            dateFrom={dateFrom}
            dateTo={dateTo}
            onChange={(from, to) => {
              setDateFrom(from);
              setDateTo(to);
            }}
            canManage={canManage}
            onHistorySaved={() => mutateOverview()}
            historyNote="Spend comes from the same Meta ad data as All ads."
          />
          <span className="flex items-center gap-2 font-label text-xs font-semibold text-[#475569]">
            <span className="h-2 w-2 rounded-full bg-emerald-500" aria-hidden="true" />
            Live — new leads arrive instantly
          </span>
          {hello && (
            <div role="group" aria-label="Ready-made hello" className="contents md:flex md:items-center md:gap-2 md:border-l md:border-[#e2e8f0] md:pl-3">
              <div className="flex items-center gap-2">
                <HoverTip
                  side="bottom"
                  text="A short thank-you that goes to people who fill a form that has no WhatsApp message of its own. It needs Meta's approval once."
                >
                  <span className="flex items-center gap-1 whitespace-nowrap font-label text-xs font-semibold text-[#475569]">
                    Ready-made hello
                    <Info size={12} className="text-[#94a3b8]" aria-hidden="true" />
                  </span>
                </HoverTip>
                <span className={cn("whitespace-nowrap rounded-full px-2 py-0.5 font-label text-xs font-bold", hello.className)}>
                  {hello.label}
                </span>
              </div>
              {canManage && hello.button && (
                <button type="button" onClick={handleSetupHello} disabled={settingUpHello} className={TOOLBAR_BUTTON}>
                  {settingUpHello ? "Sending…" : hello.button}
                </button>
              )}
            </div>
          )}
          <span className="hidden flex-1 md:block" />
          {canManage && (
            <button
              type="button"
              onClick={handleSync}
              disabled={syncing}
              title="Re-read your forms and pick up any lead from the last two days"
              className={cn(TOOLBAR_BUTTON, "ml-auto md:ml-0")}
            >
              <RefreshCw size={13} className={syncing ? "animate-spin" : ""} />
              {syncing ? "Syncing…" : "Sync forms"}
            </button>
          )}
        </div>

        {overviewError && !overview ? (
          <LoadErrorCard title="Could not load your forms" message={errorMessage(overviewError)} onRetry={() => mutateOverview()} />
        ) : (
          <>
            <InstantFormStatCards
              stats={overview?.totals}
              spendAvailable={overview?.spend_available}
              leadsExtra={{ label: "Forms", value: overview?.forms.length }}
            />
            <section aria-label="Instant forms" className="overflow-hidden rounded-2xl border border-[#e2e8f0] bg-white shadow-sm">
              {overview && overview.forms.length === 0 ? (
                <p className="px-4 py-16 text-center font-body text-sm text-[#94a3b8]">No instant forms on this Page yet.</p>
              ) : (
                <>
                <div className="space-y-2 p-3 md:hidden">
                  {overview
                    ? formPages.pageItems.map((form) => (
                        <FormCard
                          key={form.form_id}
                          form={form}
                          hello={overview.hello_template?.status}
                          canManage={canManage}
                          busy={helloBusy === form.form_id}
                          onToggleHello={(next) => handleToggleHello(form.form_id, next)}
                          onOpen={() => openForm(form.form_id)}
                        />
                      ))
                    : Array.from({ length: 4 }, (_, index) => (
                        <div key={index} className="h-24 animate-pulse rounded-2xl bg-stone-200/70" />
                      ))}
                </div>
                <div className="hidden overflow-x-auto md:block">
                  <table className="w-full min-w-[860px]">
                    <thead>
                      <tr className="border-b border-[#eef2f6]">
                        {COLUMNS.map((column) => (
                          <th
                            key={column.label}
                            className={cn(
                              "whitespace-nowrap px-4 py-3 font-label text-[10px] font-bold uppercase tracking-wider text-on-surface-muted",
                              column.right ? "text-right" : "text-left",
                            )}
                          >
                            {column.label}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#f1f5f9]">
                      {overview
                        ? formPages.pageItems.map((form) => (
                            <FormRow
                              key={form.form_id}
                              form={form}
                              hello={overview.hello_template?.status}
                              canManage={canManage}
                              busy={helloBusy === form.form_id}
                              onToggleHello={(next) => handleToggleHello(form.form_id, next)}
                              onOpen={() => openForm(form.form_id)}
                            />
                          ))
                        : Array.from({ length: 4 }, (_, index) => (
                            <tr key={index}>
                              {COLUMNS.map((column) => (
                                <td key={column.label} className="px-4 py-3">
                                  <div className="h-3 w-full max-w-[120px] animate-pulse rounded bg-stone-200/70" />
                                </td>
                              ))}
                            </tr>
                          ))}
                    </tbody>
                  </table>
                </div>
                </>
              )}
              <Pagination page={formPages.page} total={formPages.total} onPageChange={formPages.setPage} noun="forms" />
            </section>
          </>
        )}
      </div>
    );
  }

  return <div>{renderSetup()}</div>;
}
