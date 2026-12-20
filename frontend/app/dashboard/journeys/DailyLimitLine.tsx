"use client";
import { useState } from "react";
import useSWR from "swr";
import { toast } from "sonner";
import MessageHoursLink from "@/components/business-details/MessageHoursLink";
import { BTN_PRIMARY, BTN_SECONDARY, Field, INPUT_CLS, Sheet, errorText } from "@/app/dashboard/bookings/bookingsUi";
import { journeysApi } from "@/lib/journeysApi";

/** Message hours (the one existing setting) and the journeys' own daily limit per customer. */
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
        A journey step waits once a customer has had {cap} automatic {cap === 1 ? "message" : "messages"} today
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
          title="Daily limit for journeys"
          onClose={() => setOpen(false)}
          footer={
            <>
              <button type="button" className={BTN_SECONDARY} onClick={() => setOpen(false)} disabled={busy}>Not now</button>
              <button type="button" className={BTN_PRIMARY} onClick={save} disabled={busy || !valid}>{busy ? "Saving…" : "Save"}</button>
            </>
          }
        >
          <Field label={`Automatic messages a customer can get in a day (1–${max})`} htmlFor="journey-cap"
            hint="Counts every automatic message that day, from any sender. Only journey steps wait for the next day; messages before an appointment never wait.">
            <input id="journey-cap" inputMode="numeric" className={INPUT_CLS} value={value} onChange={(e) => setValue(e.target.value)} />
          </Field>
        </Sheet>
      ) : null}
    </div>
  );
}
