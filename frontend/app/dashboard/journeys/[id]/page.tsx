"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import useSWR from "swr";
import { toast } from "sonner";
import { ArrowLeft } from "lucide-react";
import { BTN_DANGER, BTN_PRIMARY, BTN_SECONDARY, ConfirmSheet, Field, INPUT_CLS, Notice, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { Select } from "@/components/ui/Select";
import { api, type WabaTemplate } from "@/lib/api";
import { journeysApi, type Journey, type JourneyPriority, type JourneyTrigger } from "@/lib/journeysApi";
import { cn } from "@/lib/utils";
import { placeholderCount } from "../../leads/leadReplyLogic";
import { useJourneyAccess } from "../access";
import { JourneyReport } from "../JourneyReport";
import { JourneyRuns } from "../JourneyRuns";
import { JourneySteps } from "../JourneySteps";
import { TestSheet } from "../TestSheet";
import { BOOKING_TRIGGERS, DETAIL_FIELDS, MAX_HOURS_BEFORE, OFFER_TRIGGERS, PRESETS, PRIORITY_OPTIONS, TRIGGER_OPTIONS, defaultFill, draftFromJourney, draftToBody, firstProblem, newDraft,
  priorityHint, waitLabel, withTrigger,
  type JourneyDraft } from "../journeysLogic";

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-bold uppercase tracking-wide text-ink-muted">{title}</h2>
      {children}
    </section>
  );
}

/** One journey: /dashboard/journeys/new (optionally ?preset=…) or /dashboard/journeys/<id>. */
export default function JourneyEditorPage() {
  const params = useParams<{ id: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const isNew = params.id === "new";
  const { loading, canView, canManage } = useJourneyAccess();

  const { data: journeys, mutate: mutateList } = useSWR(canView ? "journeys/list" : null, journeysApi.list, { revalidateOnFocus: false });
  const saved: Journey | undefined = isNew ? undefined : journeys?.find((j) => j.id === params.id);
  const { data: templates } = useSWR(canView ? "templates/list" : null, () => api.templates.list(), { revalidateOnFocus: false });
  // If the list can't load, the picker hides and the saved choice is kept.
  const { data: services } = useSWR(canView ? "journeys/services" : null, journeysApi.services, { revalidateOnFocus: false, shouldRetryOnError: false });

  const [draft, setDraft] = useState<JourneyDraft | null>(null);
  const [base, setBase] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [showProblem, setShowProblem] = useState(false);
  const [testing, setTesting] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Load once: a saved journey, a ready-made one, or a blank one.
  useEffect(() => {
    if (draft) return;
    if (isNew) {
      const preset = PRESETS.find((p) => p.key === search.get("preset"));
      const d = preset ? preset.build() : newDraft();
      setDraft(d);
      setBase("");
    } else if (saved) {
      const d = draftFromJourney(saved);
      setDraft(d);
      setBase(JSON.stringify(d));
    }
  }, [draft, isNew, saved, search]);

  const approved = useMemo(() => (templates ?? []).filter((t: WabaTemplate) => t.status === "APPROVED"), [templates]);
  // Unpicked blanks: the name, then this start's details (journeysLogic.defaultFill), as the step editor shows them.
  const varsFor = (name: string) =>
    defaultFill(placeholderCount(approved.find((t) => t.name === name)?.body_text), draft ? DETAIL_FIELDS[draft.trigger] : []);
  const dirty = draft ? JSON.stringify(draft) !== base : false;
  const problem = draft ? firstProblem(draft) : null;
  const inItNow = saved?.in_it_now ?? 0;
  const readOnly = !canManage;

  if (!loading && !canView) return <div className="p-4 sm:p-6"><Notice>You don&apos;t have access to Journeys.</Notice></div>;
  if (!isNew && journeys && !saved) {
    return (
      <div className="p-4 sm:p-6">
        <Notice>This journey isn&apos;t here any more. <Link href="/dashboard/journeys" className="font-bold text-primary">Back to Journeys</Link></Notice>
      </div>
    );
  }
  if (!draft) return <p className="p-6 text-sm text-ink-muted">Loading…</p>;

  const set = (patch: Partial<JourneyDraft>) => setDraft({ ...draft, ...patch });

  async function save(enabled?: boolean) {
    if (!draft) return;
    setShowProblem(true);
    if (problem) {
      toast.error(problem.message);
      return;
    }
    setBusy(true);
    try {
      const next = { ...draft, enabled: enabled ?? draft.enabled };
      const body = draftToBody(next, varsFor);
      const out = isNew ? await journeysApi.create(body) : await journeysApi.update(params.id, body);
      await mutateList();
      setDraft(next);
      setBase(JSON.stringify(next));
      toast.success(enabled === undefined ? "Saved" : enabled ? "Saved and switched on" : "Saved and switched off");
      if (isNew) router.replace(`/dashboard/journeys/${out.id}`);
    } catch (e) {
      toast.error(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function switchOnOff(on: boolean) {
    if (dirty || isNew) return save(on);
    setBusy(true);
    try {
      await journeysApi.setEnabled(params.id, on);
      await mutateList();
      const next = { ...draft!, enabled: on };
      setDraft(next);
      setBase(JSON.stringify(next));
      toast.success(on ? "Switched on" : "Switched off");
    } catch (e) {
      toast.error(errorText(e, "Could not change that. Try again."));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await journeysApi.remove(params.id);
      await mutateList();
      toast.success("Journey deleted");
      router.replace("/dashboard/journeys");
    } catch (e) {
      toast.error(errorText(e));
      setBusy(false);
    }
  }

  // Switched-off services stay listed only while this journey still uses them.
  const serviceOptions = (services ?? []).filter((s) => s.active || draft.services.includes(s.id)).map((s) => ({ value: s.id, label: s.active ? s.name : `${s.name} (off)` }));

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-4 sm:p-6">
      <Link href="/dashboard/journeys" className="inline-flex items-center gap-1 text-sm font-bold text-primary hover:underline">
        <ArrowLeft className="h-4 w-4" aria-hidden /> Journeys
      </Link>

      {!isNew && inItNow > 0 && dirty ? (
        <Notice tone="amber">
          {inItNow} {inItNow === 1 ? "customer is" : "customers are"} in this journey. They keep the old steps; new starts get these.
        </Notice>
      ) : null}

      <Field label="Name" htmlFor="journey-name">
        <input id="journey-name" className={INPUT_CLS} value={draft.name} maxLength={90} disabled={readOnly}
          onChange={(e) => set({ name: e.target.value })} placeholder="e.g. After the visit" />
      </Field>

      <Section title="Starts when">
        <Select value={draft.trigger} options={TRIGGER_OPTIONS} disabled={readOnly} aria-label="Starts when"
          onChange={(v) => setDraft(withTrigger(draft, v as JourneyTrigger))} />
        {draft.trigger === "birthday" ? (
          <p className="text-[13px] text-ink-muted">
            Starts from 10 AM on the day. The birthday comes from the customer&apos;s details: typed in, a CSV column, or an ad or WhatsApp form.
          </p>
        ) : null}
        {draft.trigger === "next_visit_due" ? (
          <p className="text-[13px] text-ink-muted">
            Starts from 10 AM the day before. For customers marked Came with only a next visit date saved, not a booking: a
            booking has its own reminder. A step due after the visit day is not sent.
          </p>
        ) : null}
        {OFFER_TRIGGERS.has(draft.trigger) ? (
          <div className="flex flex-col gap-1">
            <label className="flex items-center gap-2 text-sm text-ink">
              Start
              <input type="number" min={1} max={MAX_HOURS_BEFORE} className={cn(INPUT_CLS, "w-20")} value={draft.hoursBefore}
                disabled={readOnly} aria-label="Hours before the end" onChange={(e) => set({ hoursBefore: e.target.value })} />
              hours before it ends
            </label>
            <p className="text-[13px] text-ink-muted">
              {draft.trigger === "coupon_unused"
                ? "For customers who got the code in a broadcast and haven't used it. Stops once they use it or the code ends."
                : draft.trigger === "sale_ending_cart"
                  ? "For customers with a sale item in their cart in the last 30 days and no order since. Stops when the sale ends."
                  : "For customers who asked about a sale item in the last 30 days and haven't ordered since. Stops when the sale ends."}
            </p>
            <p className="text-[13px] text-ink-muted">
              People who join later get only the steps that still fit before the end. A step held past the end (message
              hours, the daily limit or another journey that day) is not sent.
            </p>
          </div>
        ) : null}
        {!BOOKING_TRIGGERS.has(draft.trigger) ? null : services ? (
          <div className="flex flex-col gap-2 text-sm text-ink">
            <label className="flex items-center gap-2">
              <input type="radio" name="svc" checked={draft.services.length === 0} disabled={readOnly} onChange={() => set({ services: [] })} />
              For every service
            </label>
            <label className="flex items-center gap-2">
              <input type="radio" name="svc" checked={draft.services.length > 0} disabled={readOnly || !serviceOptions.length}
                onChange={() => set({ services: serviceOptions.slice(0, 1).map((o) => o.value) })} />
              Only for some services
            </label>
            {draft.services.length > 0 ? (
              <div className="ml-6 flex flex-wrap gap-2">
                {serviceOptions.map((o) => (
                  <label key={o.value} className="flex items-center gap-1.5 rounded-lg border border-[#e2e8f0] px-2 py-1">
                    <input type="checkbox" checked={draft.services.includes(o.value)} disabled={readOnly}
                      onChange={(e) => set({ services: e.target.checked ? [...draft.services, o.value] : draft.services.filter((x) => x !== o.value) })} />
                    {o.label}
                  </label>
                ))}
              </div>
            ) : null}
          </div>
        ) : draft.services.length ? (
          <p className="text-sm text-ink-secondary">Only for {draft.services.length} chosen {draft.services.length === 1 ? "service" : "services"}.</p>
        ) : null}
      </Section>

      <Section title="Steps">
        <JourneySteps
          steps={draft.steps}
          onChange={(steps) => set({ steps })}
          approved={approved}
          allTemplates={templates ?? []}
          details={DETAIL_FIELDS[draft.trigger]}
          waitText={waitLabel(draft.trigger)}
          disabled={readOnly}
          problemStep={showProblem ? problem?.step ?? null : null}
        />
      </Section>

      <Section title="Priority">
        <Select value={draft.priority} options={PRIORITY_OPTIONS} disabled={readOnly} aria-label="Priority" className="w-48"
          onChange={(v) => set({ priority: v as JourneyPriority })} />
        <p className="text-[13px] text-ink-muted">{priorityHint(draft.trigger)}</p>
      </Section>

      <Section title="Stops when">
        <label className="flex items-center gap-2 text-sm text-ink">
          <input type="checkbox" checked={draft.stopBooked} disabled={readOnly} onChange={(e) => set({ stopBooked: e.target.checked })} />
          They book again
        </label>
        <label className="flex items-center gap-2 text-sm text-ink">
          <input type="checkbox" checked={draft.stopReply} disabled={readOnly} onChange={(e) => set({ stopReply: e.target.checked })} />
          They reply
        </label>
        <label className="flex items-center gap-2 text-sm text-ink">
          <input type="checkbox" checked={draft.stopOrdered} disabled={readOnly} onChange={(e) => set({ stopOrdered: e.target.checked })} />
          They place an order
        </label>
        <p className="text-[13px] text-ink-muted">Always: they say STOP, or your team takes over the chat (it waits until the chat is handed back).</p>
      </Section>

      {showProblem && problem ? <Notice tone="red">{problem.message}</Notice> : null}

      {!isNew ? (
        <>
          <Section title="Report">
            <JourneyReport journeyId={params.id} />
          </Section>
          <Section title="Who's in it">
            <JourneyRuns journeyId={params.id} steps={saved?.steps.length ?? draft.steps.length} version={saved?.version} canManage={canManage} />
          </Section>
        </>
      ) : null}

      {canManage ? (
        <div className="sticky bottom-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom,0px)+0.5rem)] lg:bottom-4 z-20 -mx-1 rounded-2xl border border-[#e2e8f0] bg-white px-4 py-3 shadow-[0_-4px_12px_rgba(15,23,42,0.06)]">
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={BTN_PRIMARY} disabled={busy || (!dirty && !isNew)} onClick={() => void save()}>
              {busy ? "Saving…" : isNew ? "Save" : dirty ? "Save changes" : "Saved"}
            </button>
            <button type="button" className={BTN_SECONDARY} disabled={busy} onClick={() => void switchOnOff(!draft.enabled)}>
              {draft.enabled ? (dirty ? "Save and switch off" : "Switch off") : dirty || isNew ? "Save and switch on" : "Switch on"}
            </button>
            <button type="button" className={BTN_SECONDARY} disabled={busy || isNew || dirty} onClick={() => setTesting(true)}
              title={isNew || dirty ? "Save first to test" : undefined}>
              {isNew || dirty ? "Save first to test" : "Test on my number"}
            </button>
            {!isNew ? (
              <button type="button" className={`${BTN_DANGER} ml-auto`} disabled={busy} onClick={() => setDeleting(true)}>Delete</button>
            ) : null}
          </div>
        </div>
      ) : null}

      {testing ? <TestSheet journeyId={params.id} onClose={() => setTesting(false)} /> : null}
      {deleting ? (
        <ConfirmSheet
          title={`Delete ${saved?.name ?? "this journey"}?`}
          body={
            <>
              Its history and report go too, and {inItNow > 0 ? `the ${inItNow} ${inItNow === 1 ? "customer" : "customers"} in it stop getting it` : "this can't be undone"}.
              To keep the report, switch it off instead.
            </>
          }
          confirmLabel="Delete"
          tone="danger"
          busy={busy}
          onConfirm={() => void remove()}
          onClose={() => setDeleting(false)}
        />
      ) : null}
    </div>
  );
}
