"use client";
import { useState } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import MessageHoursLink from "@/components/business-details/MessageHoursLink";
import { BTN_PRIMARY, BTN_SECONDARY, Field, INPUT_CLS, Sheet, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi } from "@/lib/journeysApi";

const LIMIT_NAME = "Automatic messages per customer per day";
const WAITS = "Journeys, follow-ups and offer reminders";
const ALWAYS_GO = "Broadcasts, order and booking updates, payment messages, auto-messages and replies";

/** Message hours (the one existing setting) and the business's one daily limit per customer (services/daily_limit.py). */
export function DailyLimitLine({ canManage }: { canManage: boolean }) {
  const { data, mutate } = useSWR("journeys/settings", journeysApi.settings, { revalidateOnFocus: false });
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const cap = data?.daily_cap ?? 3;
  const max = data?.max_cap ?? 10;
  const n = Number(value);
  const valid = /^\d+$/.test(value.trim()) && n >= 1 && n <= max;

  async function save() {
    setBusy(true);
    try {
      await mutate(await journeysApi.saveSettings(n), { revalidate: false });
      toast.success("Daily limit saved");
      setOpen(false);
    } catch (e) {
      toast.error(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-1 rounded-xl border border-[#e2e8f0] bg-[#f8fafc] px-3 py-2 text-[13px] leading-snug text-ink sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-2">
      <MessageHoursLink />
      <span aria-hidden className="hidden text-ink-muted sm:inline">·</span>
      <span>
        {LIMIT_NAME}: <b>{cap}</b>
        {canManage ? (
          <>
            {" · "}
            <button type="button" className="font-semibold text-primary hover:underline" onClick={() => { setValue(String(cap)); setOpen(true); }}>
              Change ›
            </button>
          </>
        ) : null}
      </span>
      {open ? (
        <Sheet
          title={LIMIT_NAME}
          onClose={() => setOpen(false)}
          footer={
            <>
              <button type="button" className={BTN_SECONDARY} onClick={() => setOpen(false)} disabled={busy}>Not now</button>
              <button type="button" className={BTN_PRIMARY} onClick={save} disabled={busy || !valid}>{busy ? "Saving…" : "Save"}</button>
            </>
          }
        >
          <Field label={`From 1 to ${max}`} htmlFor="journey-cap"
            hint="Counts every automatic message that day. Replies to the customer and OTPs don't count.">
            <input id="journey-cap" inputMode="numeric" className={INPUT_CLS} value={value} onChange={(e) => setValue(e.target.value)} />
          </Field>
          <dl className="flex flex-col gap-2 text-[13px] leading-snug text-ink-secondary">
            <div>
              <dt className="font-bold text-ink">Waits for the next day once the limit is reached</dt>
              <dd>{WAITS}</dd>
            </div>
            <div>
              <dt className="font-bold text-ink">Always goes</dt>
              <dd>{ALWAYS_GO}</dd>
            </div>
          </dl>
          <p className="text-[13px] leading-snug text-ink-muted">
            Journeys that start when a booking advance is paid or an order&apos;s date moves always go too. A step
            you set not to wait skips this limit, but a customer still gets only one journey message a day.
          </p>
        </Sheet>
      ) : null}
    </div>
  );
}
